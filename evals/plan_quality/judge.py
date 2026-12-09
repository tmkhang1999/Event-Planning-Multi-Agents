"""LLM judge for plan writing quality, and its agreement with hand scores.

Scores each plan in plans.json on rubric.json (1-5 per criterion, with a one-line reason), blind to the
model that wrote it. Run from the repo root:

  venv/bin/python evals/plan_quality/judge.py --judge gpt-5.4-mini --out judge-5.4-mini.json
  venv/bin/python evals/plan_quality/judge.py --compare judge-5.4-mini.json

The judge is trusted on new plans only as far as --compare shows it agrees with human_scores.json.
"""
import argparse
import json
import logging
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from pydantic import BaseModel, Field  # noqa: E402

logger = logging.getLogger("plan_quality")
RUBRIC = json.loads((HERE / "rubric.json").read_text(encoding="utf-8"))
CRITERIA = [c["id"] for c in RUBRIC["criteria"]]


class Mark(BaseModel):
    reason: str = Field(description="One sentence naming the specific tasks or numbers behind the score.")
    score: int = Field(ge=1, le=5)


class Marks(BaseModel):
    fit: Mark
    complete: Mark
    timing: Mark
    prices: Mark
    clarity: Mark


JUDGE_PROMPT = """You are an experienced event planner reviewing a schedule another planner wrote for a client.
Score it on each criterion from 1 to 5 using the anchors; 2 and 4 sit between them. Be strict: a plan an
experienced planner would have to rework substantially scores 2 or lower on that criterion. Judge only what
is written; totals and currency were already checked by code. Write each reason before its score.

{rubric}

Client brief:
{brief}

Planner's summary for the client:
{summary}

Budget check (computed in code): planned {planned} of {limit} {currency}.

Schedule (task | effort | deadline | cost in {currency}):
{tables}
"""


def rubric_text() -> str:
    out = []
    for c in RUBRIC["criteria"]:
        a = c["anchors"]
        out.append(f"{c['id']} - {c['name']}: {c['question']}\n  1: {a['1']}\n  3: {a['3']}\n  5: {a['5']}")
    return "\n".join(out)


def plan_text(plan: dict) -> str:
    parts = []
    for name, rows in plan["tables"].items():
        lines = [" | ".join(str(x) for x in r) for r in (rows or [])[1:]]
        parts.append(f"{name}:\n" + "\n".join(lines))
    return "\n\n".join(parts)


def judge(plans: list, model: str) -> dict:
    from langchain_core.prompts import ChatPromptTemplate
    from modules.services.llm import chat_model
    chain = ChatPromptTemplate.from_messages([("system", JUDGE_PROMPT)]) | \
        chat_model(model, temperature=0, role="main").with_structured_output(Marks)
    out = {}
    for p in plans:
        b = p.get("budget_check") or {}
        try:
            marks = chain.invoke({"rubric": rubric_text(), "brief": json.dumps(p["input"], ensure_ascii=False),
                                  "summary": p.get("summary") or "(none)", "planned": b.get("planned_total"),
                                  "limit": b.get("budget_limit"), "currency": p.get("currency"),
                                  "tables": plan_text(p)})
        except Exception as e:  # one failed plan must not lose the others
            logger.error("judge failed on %s: %s: %s", p["id"], type(e).__name__, e)
            continue
        out[p["id"]] = {c: getattr(marks, c).score for c in CRITERIA}
        out[p["id"]]["reasons"] = {c: getattr(marks, c).reason for c in CRITERIA}
        print(p["id"], " ".join(f"{c} {out[p['id']][c]}" for c in CRITERIA), flush=True)
    return out


def _rank(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(a, b) -> float | None:
    ra, rb = _rank(a), _rank(b)
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = sum((x - ma) ** 2 for x in ra) ** 0.5
    vb = sum((y - mb) ** 2 for y in rb) ** 0.5
    return cov / (va * vb) if va and vb else None


def compare(judged: dict, human: dict, plans: list) -> None:
    ids = [p["id"] for p in plans if p["id"] in judged and p["id"] in human]
    print(f"{len(ids)} plans scored by both")
    for c in CRITERIA + ["mean"]:
        get = (lambda s, i: sum(s[i][k] for k in CRITERIA) / len(CRITERIA)) if c == "mean" else (lambda s, i: s[i][c])
        h, j = [get(human, i) for i in ids], [get(judged, i) for i in ids]
        within1 = sum(abs(x - y) <= 1 for x, y in zip(h, j)) / len(ids)
        bias = sum(y - x for x, y in zip(h, j)) / len(ids)
        rho = spearman(h, j)
        print(f"  {c:9} within 1: {within1:4.0%}  judge minus human: {bias:+.2f}  rank corr: "
              f"{'n/a' if rho is None else f'{rho:+.2f}'}")
    by_model = {}
    for p in plans:
        if p["id"] in ids:
            by_model.setdefault(p["model"], []).append(p["id"])
    for m, ms in by_model.items():
        hm = sum(sum(human[i][k] for k in CRITERIA) for i in ms) / (len(ms) * len(CRITERIA))
        jm = sum(sum(judged[i][k] for k in CRITERIA) for i in ms) / (len(ms) * len(CRITERIA))
        print(f"  {m:12} human {hm:.2f}  judge {jm:.2f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plans", default=str(HERE / "plans.json"))
    ap.add_argument("--judge", help="model name, e.g. gpt-5.4-mini")
    ap.add_argument("--out", help="where to write the judge's scores")
    ap.add_argument("--compare", help="a judge output file to compare with human_scores.json")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    plans = json.loads(Path(args.plans).read_text(encoding="utf-8"))["plans"]
    if args.judge:
        scores = judge(plans, args.judge)
        if args.out:
            Path(args.out).write_text(json.dumps({"judge": args.judge, "scores": scores}, indent=1), encoding="utf-8")
    if args.compare:
        judged = json.loads(Path(args.compare).read_text(encoding="utf-8"))["scores"]
        human = json.loads((HERE / "human_scores.json").read_text(encoding="utf-8"))["scores"]
        compare(judged, human, plans)


if __name__ == "__main__":
    main()
