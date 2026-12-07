"""One line per saved run of the realistic chat eval: accuracy, speed, tokens and cost, as a Markdown table.

    venv/bin/python tests/realistic/run_table.py [more.json ...]

Reads every run file in tests/realistic/results (and any given as arguments). No model, no network.
Right / wrong stated as fact come from the grades in the file (as graded at the time; graders changed over
the project, see PROGRESS.md) or, when the file has none, from the grade store. Cost is tokens times the
price of the model named in the file name (PRICES below, USD per 1M tokens, input and output); the token
counts are those the API reported for the chat calls of each message, embeddings left out.
"""
import collections
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import grade_store  # noqa: E402

PRICES = {"gpt4omini": (0.15, 0.60), "gpt54": (0.15, 0.60), "gpt6luna": (0.10, 0.50)}


def price_for(name: str) -> tuple:
    return next((p for key, p in PRICES.items() if key in name.replace("-", "")), PRICES["gpt6luna"])


def line(path: Path, store: dict) -> str | None:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"skipped {path.name}: {type(e).__name__}: {e}", file=sys.stderr)
        return None
    if not isinstance(rows, list) or not rows or "s" not in rows[0]:
        return None   # not a run file (a route file, labels, ...)
    n = len(rows)
    grades, source = [o.get("grade") for o in rows], "file"
    if not any(grades):
        stored = [grade_store.grade_of(store, o)[0] for o in rows]
        grades, source = (stored, "store") if sum(g is not None for g in stored) >= 0.9 * n else ([None] * n, "-")
    path_of = grade_store.path_of
    right = sum(g == "right" for g in grades)
    fact = sum(g == "wrong" and path_of(o) in ("builder", "lookup", "sql") for g, o in zip(grades, rows))
    secs = sorted(o["s"] for o in rows if o.get("s") is not None)
    tin = sum(o.get("tok_in") or 0 for o in rows)
    tout = sum(o.get("tok_out") or 0 for o in rows)
    p_in, p_out = price_for(path.name)
    cost = (tin * p_in + tout * p_out) / 1e6
    paths = collections.Counter(path_of(o) or "-" for o in rows)
    graded = f"{right} ({right / n:.0%}) | {fact} ({fact / n:.0%})" if source != "-" else "- | -"
    return (f"| {path.name} | {n} | {graded} | {source} | {statistics.median(secs):.1f} | "
            f"{secs[int(len(secs) * 0.9)]:.1f} | {tin / n:.0f} | {tout / n:.0f} | {cost:.3f} | {1000 * cost / n:.2f} | "
            + ", ".join(f"{k} {v}" for k, v in paths.most_common()) + " |")


def main(argv: list) -> int:
    store = grade_store.load_store()
    files = sorted((HERE / "results").glob("*.json")) + [Path(a) for a in argv]
    print("| run file | messages | right | wrong stated as fact | grades from | median s | p90 s | input tokens / msg "
          "| output tokens / msg | run USD | USD per 1000 msgs | paths |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for f in files:
        text = line(f, store)
        if text:
            print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
