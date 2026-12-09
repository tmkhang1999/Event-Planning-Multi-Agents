"""End-to-end /chat on the ChatGPT-made logs: sessions in order (follow-ups see history), then a judge.

  venv/bin/python <this> run <refs.json> <out.json>     the agent answers every message
  venv/bin/python <this> para <refs.json> <paraphrases.jsonl> <out.json>
                                                        reworded messages, each after its original earlier
                                                        turns; only the reworded turn is scored
  venv/bin/python <this> judge <out.json> [model]       grades each answer with a model, prints the summary
  venv/bin/python <this> summary <out.json>             the summary again, from a judged file
  venv/bin/python <this> robust <judged.json> <judged_para.json>
                                                        same grade on the original and its rewording?
Scores are kept per stage so a change can be traced to the step it fixed or broke:
  decision  what the action step chose (trace.path: builder / sql / clarify / reply / legacy) against the
            reply types the message accepts ("accept" field, or the default for its kind)
  rows      the rows shown against the reference rows (rows_ok)
  reply     the judge's grade of the final text, and the reply type the judge saw in it
Set REAL_DATA=heldout to run on the held-out event (tests/realistic/heldout); tune on dev only.
Run from the repo root. Paid API: check prices first. Measured Dec 2026: about 4,100 input and 410 output
tokens per message, so 250 messages cost about $0.22 on gpt-4o-mini and $0.16 on gpt-6-luna.
  E2E_MODEL    model for /chat (default gpt-4o-mini; gpt-6-luna is the production default)
  E2E_PRICE    "input,output" USD per 1M tokens for the spend counter (default 0.15,0.6)
  E2E_MAX_USD  hard stop once the run has spent this much (default 0.5); partial results are saved
  E2E_SHARD    "k/n": run only the k-th of n groups of sessions. Start n processes with k = 1..n and
               out.k.json, then `join <refs.json> out.json out.1.json ... out.n.json`: n times faster
               (the spend cap is per process)
For new final-answer audits use answer_eval.py on the saved run (no new model calls).
Legacy grading: rows_ok.py marks answers whose rows match the reference, grade_dump.py prints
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
from test_sql_gold import count_named, rows_match  # noqa: E402  (real_db put tests/ on the path)

logging.disable(logging.CRITICAL)

# reply types a message may get, by kind, when the message has no "accept" field (dev logs)
KIND_ACCEPT = {"simple": ["answer"], "hard": ["answer"], "follow_up": ["answer"],
               "ambiguous": ["ask", "answer_with_assumption"], "out_of_scope": ["not_stored", "decline_write"],
               "noise": ["chat"]}
# what the action flow did, as a reply type group; "answer_with_assumption" is a query too
# options: code asked back with one option per candidate; choice: a picked option was answered.
PATH_GROUP = {"builder": "answer", "lookup": "answer", "overview": "answer", "sql": "answer", "clarify": "ask",
              "options": "ask", "choice": "answer", "reply": "reply"}
GROUP_OF = {"answer": "answer", "answer_with_assumption": "answer", "ask": "ask", "not_stored": "reply",
            "decline_write": "reply", "chat": "reply"}


def accepted(m):
    return m.get("accept") or KIND_ACCEPT.get(m.get("kind"), ["answer"])


def decision_ok(o):
    """Code-only check of the action step: did it take a path one of the accepted reply types can come from?
    None when the path is unknown (legacy flow, crash), so those are counted apart, not as wrong."""
    trace = o.get("trace") or {}
    group = PATH_GROUP.get(trace.get("path"))
    if group is None:
        return None
    if trace.get("path") == "lookup" and (trace.get("lookup") or {}).get("found") is False:
        group = "reply"   # searched, read, and said it is not recorded: the reply a not-stored question wants
    return group in {GROUP_OF[a] for a in accepted(o)}


def join(refs_path, out_path, parts):
    """Put shard files back in the order of the refs; says how many messages are missing."""
    got = {o["id"]: o for p in parts for o in json.loads(Path(p).read_text(encoding="utf-8"))}
    ids = [m["id"] for m in json.loads(Path(refs_path).read_text(encoding="utf-8"))]
    out = [got[i] for i in ids if i in got]
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"{len(out)} of {len(ids)} messages joined; {len(ids) - len(out)} missing")


def run(refs_path, out_path, msgs=None):
    from langchain_community.callbacks import get_openai_callback
    from conftest import import_graph_module
    tmp = Path(tempfile.mkdtemp())
    db, _ = make_real_db(tmp / "r.sqlite")
    mod = import_graph_module("modules.services.graphs.event_database.event_sql")
    memory = import_graph_module("modules.services.graphs.event_database.memory")
    model = os.getenv("E2E_MODEL", "gpt-4o-mini")
    bot = mod.EventChatbot(model, db, memory=memory.ConversationMemory(str(tmp / "m.sqlite")))
    msgs = msgs if msgs is not None else json.loads(Path(refs_path).read_text(encoding="utf-8"))
    shard = os.getenv("E2E_SHARD")   # "2/4": the second quarter of the sessions; sessions never share state
    if shard:
        k, n = (int(x) for x in shard.split("/"))
        order = {s_: i for i, s_ in enumerate(dict.fromkeys(m["session"] for m in msgs))}
        msgs = [m for m in msgs if order[m["session"]] % n == k - 1]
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
        trace = r.get("trace") or {}
        out.append({**m, "answer": str(r.get("answer") or ""), "rows": rows[:50], "tool": r.get("tool"),
                    "query": r.get("query") if isinstance(r.get("query"), str) else str(r.get("query") or ""),
                    "qtype": str(r.get("question_type") or ""), "error": err, "s": round(time.time() - t0, 2),
                    "tok_in": cb.prompt_tokens, "tok_out": cb.completion_tokens, "trace": trace})
        out[-1]["decision_ok"] = decision_ok(out[-1])
        spent += (cb.prompt_tokens * p_in + cb.completion_tokens * p_out) / 1e6
        print(m["id"], m["kind"], trace.get("path"), "revised" if trace.get("revised") else "",
              f"{out[-1]['s']}s", f"${spent:.4f}", "ERR" if err else "", flush=True)
        if len(out) >= 3 and all(o["answer"] == bot.FAILED_ERROR and not o["tok_in"] for o in out[-3:]):
            # Three failed answers in a row with no tokens used: the API refuses every call (key, quota,
            # network). A whole run of these once looked like a finished run of 120 answers.
            print("STOP: three answers in a row failed without a model call; check the API key, its spend "
                  "limit and the network. Nothing after this point was run.", flush=True)
            del out[-3:]
            break
        if len(out) % 25 == 0:  # keep partial results if the run is stopped
            Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def para(refs_path, para_path, out_path):
    """Each reworded message runs in its own session after the original earlier turns of its source session,
    and is scored against the source message's reference (same meaning, so same answer)."""
    refs = {m["id"]: m for m in json.loads(Path(refs_path).read_text(encoding="utf-8"))}
    msgs = []
    for line in Path(para_path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        p = json.loads(line)
        src = refs.get(p["source"])
        if src is None:
            print(f"SKIP {p['id']}: source {p['source']} not in {refs_path}")
            continue
        session = f"para-{p['id']}"
        for t in p.get("earlier_turns") or []:
            msgs.append({**src, "id": f"{p['id']}-pre{t['turn']}", "session": session, "turn": t["turn"],
                         "text": t["text"], "wants": t.get("wants", ""), "ref": None, "score": False})
        msgs.append({**src, "id": p["id"], "source": p["source"], "session": session, "lang": p["lang"],
                     "text": p["text"], "original_text": p.get("original_text"), "score": True})
    run(refs_path, out_path, msgs)


def robust(orig_path, para_path):
    """Paraphrase consistency: an answer that is right only for the original wording is fitted to the words."""
    orig = {o["id"]: o for o in json.loads(Path(orig_path).read_text(encoding="utf-8"))}
    pairs = [(orig[p["source"]], p) for p in json.loads(Path(para_path).read_text(encoding="utf-8"))
             if p.get("score", True) and p.get("source") in orig and "grade" in p]
    if not pairs:
        sys.exit("no judged pairs: judge both files first")
    same = sum(o["grade"] == p["grade"] for o, p in pairs)
    print(f"{len(pairs)} pairs: same grade {same}; original right {sum(o['grade'] == 'right' for o, _ in pairs)};"
          f" reworded right {sum(p['grade'] == 'right' for _, p in pairs)}")
    for o, p in pairs:
        if o["grade"] != p["grade"]:
            print(f"  {o['id']:10} {o['grade']:7} -> {p['grade']:7} | {o['text'][:60]} | {p['text'][:60]}")


JUDGE = """You grade one reply of a chat assistant inside an event-planning app. The user asked about their event's data.

Message kind: {kind}
User message: {text}
Conversation before it: {history}
What the user wanted: {wants}
{ref}
Reply types accepted for this message: {accept}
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
Also say which reply type the reply is: answer (gives the data), answer_with_assumption (gives the data for
one reading and says which), ask (asks back instead of answering), not_stored (says the app does not hold
it), decline_write (says it cannot change data or send messages), chat (small talk, thanks).
Also flag reference_doubt true if the reference itself looks wrong for what the user wanted."""


def judge(out_path, model="gpt-5.4"):
    from pydantic import BaseModel
    from typing import Literal
    from modules.services.llm import chat_model

    class Grade(BaseModel):
        reason: str
        grade: Literal["right", "partial", "wrong"]
        reply_type: Literal["answer", "answer_with_assumption", "ask", "not_stored", "decline_write", "chat"]
        reference_doubt: bool

    chain = chat_model(model, temperature=0, role="main").with_structured_output(Grade)
    out = json.loads(Path(out_path).read_text(encoding="utf-8"))
    todo = [o for o in out if o.get("score", True)]  # earlier turns of a paraphrase session are context only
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
                                          ref=ref_text, accept=", ".join(accepted(o)),
                                          answer=o["answer"][:4000] or "(empty)"))
            o["grade"], o["grade_reason"], o["ref_doubt"] = g.grade, g.reason, g.reference_doubt
            o["reply_type"], o["type_ok"] = g.reply_type, g.reply_type in accepted(o)
        except Exception as e:
            o["grade"], o["grade_reason"], o["ref_doubt"] = "error", f"{type(e).__name__}: {e}", False
        if ref and ref.get("rows") is not None:
            o["rows_ok"] = rows_match(ref["rows"], o["rows"])[0] or count_named(ref["rows"], o["rows"]) or bool(
                ref.get("alt_rows") and rows_match(ref["alt_rows"], o["rows"])[0])
        return o

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(one, todo))  # grades are written into the dicts of `out`
    Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    summary(out)


def summary(out):
    out = [o for o in out if o.get("score", True) and "grade" in o]
    if not out:
        sys.exit("nothing judged yet")

    def rate(name, sel, key):
        known = [o for o in sel if o.get(key) is not None]
        if known:
            ok = sum(bool(o[key]) for o in known)
            print(f"  {name:22} {ok}/{len(known)} ({ok / len(known):.0%})" +
                  (f"  [{len(sel) - len(known)} unknown]" if len(known) < len(sel) else ""))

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
    print("-- per stage")
    for o in out:  # files from before decision_ok was stored
        o.setdefault("decision_ok", decision_ok(o))
    rate("decision (code)", out, "decision_ok")
    rate("reply type (judge)", out, "type_ok")
    rate("rows match ref", [o for o in out if o.get("ref") and o["ref"].get("rows") is not None], "rows_ok")
    paths = {}
    for o in out:
        paths.setdefault((o.get("trace") or {}).get("path") or "?", []).append(o)
    for pth, sel in sorted(paths.items()):
        line(f"path {pth}", sel)
    rev = [o for o in out if (o.get("trace") or {}).get("revised")]
    line("revised after observe", rev)
    line("grounding shown", [o for o in out if (o.get("trace") or {}).get("grounding")])


if __name__ == "__main__":
    {"run": lambda: run(sys.argv[2], sys.argv[3]),
     "join": lambda: join(sys.argv[2], sys.argv[3], sys.argv[4:]),
     "para": lambda: para(sys.argv[2], sys.argv[3], sys.argv[4]),
     "judge": lambda: judge(sys.argv[2], *(sys.argv[3:4])),
     "summary": lambda: summary(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))),
     "robust": lambda: robust(sys.argv[2], sys.argv[3])}[sys.argv[1]]()
