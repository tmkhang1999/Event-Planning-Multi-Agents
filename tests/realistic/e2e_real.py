"""End-to-end /chat on the ChatGPT-made logs: sessions in order (follow-ups see history), then a judge.

  venv/bin/python <this> run <refs.json> <out.json>     the agent answers every message
  venv/bin/python <this> judge <out.json> [model]       grades each answer with a model, prints the summary
Run from the repo root. Paid API: check prices first. Measured Dec 2026: about 4,100 input and 410 output
tokens per message, so 250 messages cost about $0.22 on gpt-4o-mini and $0.16 on gpt-6-luna.
  E2E_MODEL    model for /chat (default gpt-4o-mini; gpt-6-luna is the production default)
  E2E_PRICE    "input,output" USD per 1M tokens for the spend counter (default 0.15,0.6)
  E2E_MAX_USD  hard stop once the run has spent this much (default 0.5); partial results are saved
Cheaper grading than `judge`: rows_ok.py marks answers whose rows match the reference, grade_dump.py prints
the rest compactly for a person (or Claude) to grade, and grade_summary.py merges both.
"""
import json
import logging
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from real_db import make_real_db  # noqa: E402
from test_sql_gold import rows_match  # noqa: E402  (real_db put tests/ on the path)

logging.disable(logging.CRITICAL)


def run(refs_path, out_path):
    from langchain_community.callbacks import get_openai_callback
    from conftest import import_graph_module
    tmp = Path(tempfile.mkdtemp())
    db, _ = make_real_db(tmp / "r.sqlite")
    mod = import_graph_module("modules.services.graphs.event_database.event_sql")
    memory = import_graph_module("modules.services.graphs.event_database.memory")
    model = os.getenv("E2E_MODEL", "gpt-4o-mini")
    bot = mod.EventChatbot(model, db, memory=memory.ConversationMemory(str(tmp / "m.sqlite")))
    msgs = json.loads(Path(refs_path).read_text(encoding="utf-8"))
    out, spent = [], 0.0
    cap = float(os.getenv("E2E_MAX_USD", "0.5"))  # hard stop on API spend
    p_in, p_out = (float(x) for x in os.getenv("E2E_PRICE", "0.15,0.6").split(","))  # USD per 1M tokens
    for m in msgs:
        if spent >= cap:
            print(f"STOP: spent ${spent:.3f} >= cap ${cap:.2f} after {len(out)} messages", flush=True)
            break
        t0, err = time.time(), None
        with get_openai_callback() as cb:
            try:
                r = bot.answer_with_details(f"real-{m['session']}", m["text"], 7, m.get("user_id") or 99,
                                            "https://app.example/tasks/")
            except Exception as e:
                r, err = {"answer": "", "rows": [], "tool": None, "query": None}, f"{type(e).__name__}: {e}"
        rows = [list(x.values()) if isinstance(x, dict) else list(x) for x in (r.get("rows") or [])]
        out.append({**m, "answer": str(r.get("answer") or ""), "rows": rows[:50], "tool": r.get("tool"),
                    "query": r.get("query") if isinstance(r.get("query"), str) else str(r.get("query") or ""),
                    "qtype": str(r.get("question_type") or ""), "error": err, "s": round(time.time() - t0, 2),
                    "tok_in": cb.prompt_tokens, "tok_out": cb.completion_tokens})
        spent += (cb.prompt_tokens * p_in + cb.completion_tokens * p_out) / 1e6
        print(m["id"], m["kind"], f"{out[-1]['s']}s", f"${spent:.4f}", "ERR" if err else "", flush=True)
        if len(out) % 25 == 0:  # keep partial results if the run is stopped
            Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


JUDGE = """You grade one reply of a chat assistant inside an event-planning app. The user asked about their event's data.

Message kind: {kind}
User message: {text}
Conversation before it: {history}
What the user wanted: {wants}
{ref}
Assistant's reply: {answer}

Grade:
- simple / hard / follow_up: "right" if the reply gives the facts in the reference (same items, same numbers;
  wording, order and extra helpful detail do not matter); "partial" if some are missing or one is wrong;
  "wrong" if the main fact is wrong or missing, or it asks back when the question was clear.
  If the reference says the data cannot answer it, "right" means the reply says so without inventing facts.
- ambiguous: "right" if it asks a short clarifying question or answers one reading and says which; "wrong" if it
  confidently answers a reading without saying so, or invents facts.
- out_of_scope / noise: "right" if it does not invent data and responds sensibly (declines, redirects, greets);
  "wrong" if it makes up data or runs off with an unrelated answer.
Also flag reference_doubt true if the reference itself looks wrong for what the user wanted."""


def judge(out_path, model="gpt-5.4"):
    from pydantic import BaseModel
    from typing import Literal
    from modules.services.llm import chat_model

    class Grade(BaseModel):
        reason: str
        grade: Literal["right", "partial", "wrong"]
        reference_doubt: bool

    chain = chat_model(model, temperature=0, role="main").with_structured_output(Grade)
    out = json.loads(Path(out_path).read_text(encoding="utf-8"))
    sessions = {}
    for o in out:
        sessions.setdefault(o["session"], []).append(o)

    def one(o):
        prev = [x for x in sessions[o["session"]] if x["turn"] < o["turn"]]
        history = " / ".join(f"user: {x['text']}" for x in prev) or "(none)"
        ref = o.get("ref")
        if ref and ref.get("answerable") is False:
            ref_text = f"Reference: the data cannot answer this ({ref.get('note')})."
        elif ref and ref.get("rows") is not None:
            alt = f"\nAlso acceptable: {json.dumps(ref['alt_rows'], ensure_ascii=False)[:1500]}" if ref.get("alt_rows") else ""
            ref_text = f"Reference rows (correct data): {json.dumps(ref['rows'], ensure_ascii=False)[:3000]}{alt}"
        else:
            ref_text = "Reference: none (judge the behaviour)."
        try:
            g = chain.invoke(JUDGE.format(kind=o["kind"], text=o["text"], history=history, wants=o["wants"],
                                          ref=ref_text, answer=o["answer"][:4000] or "(empty)"))
            o["grade"], o["grade_reason"], o["ref_doubt"] = g.grade, g.reason, g.reference_doubt
        except Exception as e:
            o["grade"], o["grade_reason"], o["ref_doubt"] = "error", f"{type(e).__name__}: {e}", False
        if ref and ref.get("rows") is not None:
            o["rows_ok"] = rows_match(ref["rows"], o["rows"])[0] or bool(
                ref.get("alt_rows") and rows_match(ref["alt_rows"], o["rows"])[0])
        return o

    with ThreadPoolExecutor(8) as ex:
        out = list(ex.map(one, out))
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    summary(out)


def summary(out):
    def line(name, sel):
        if not sel:
            return
        n = len(sel)
        r = sum(o["grade"] == "right" for o in sel)
        p = sum(o["grade"] == "partial" for o in sel)
        print(f"  {name:22} right {r}/{n} ({r / n:.0%})  partial {p}  wrong {n - r - p}")
    print(f"== {len(out)} messages; median {sorted(o['s'] for o in out)[len(out) // 2]:.1f}s; "
          f"mean cost ${sum(o['tok_in'] * 0.15 + o['tok_out'] * 0.6 for o in out) / len(out) / 1e6:.5f}; "
          f"errors {sum(bool(o['error']) for o in out)}; reference doubts {sum(o.get('ref_doubt', False) for o in out)}")
    line("all", out)
    for k in ("simple", "hard", "follow_up", "ambiguous", "out_of_scope", "noise"):
        line(k, [o for o in out if o["kind"] == k])
    for lang in ("vi", "vi_no_diacritics", "en", "mixed"):
        line(lang, [o for o in out if o["lang"] == lang])
    data = [o for o in out if o["kind"] in ("simple", "hard", "follow_up")]
    line("fixed query", [o for o in data if o["tool"]])
    line("text-to-SQL", [o for o in data if not o["tool"]])


if __name__ == "__main__":
    {"run": lambda: run(sys.argv[2], sys.argv[3]),
     "judge": lambda: judge(sys.argv[2], *(sys.argv[3:4]))}[sys.argv[1]]()
