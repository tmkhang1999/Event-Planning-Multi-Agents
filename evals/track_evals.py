"""Live view of every eval run log in this folder (or the one given as argv[1]); refreshes every 10 s. Ctrl-C to close.

A run is a log file that grows one line per answered message:
  *-run.log      realistic chat logs (lines start with the message id, end with seconds taken)
  e2e-*.log      gold set (lines start with OK / BAD)
Totals come from the refs file each run uses; a run whose log has a summary line ('== ') is finished.
"""
import os
import re
import sys
import time
from pathlib import Path

SP = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent
TOTALS = {"sub-": 81, "real-": 250, "e2e-": 84}  # by log name prefix
RECENT = 3 * 3600  # show runs whose log changed in the last 3 hours


def total_for(name: str) -> int:
    for prefix, n in TOTALS.items():
        if name.startswith(prefix):
            return n
    return 0


def summary_lines(path: Path) -> list:
    """The finished summary: from the run log, or from the judge output saved next to it."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return [l for l in lines if l.startswith("== ")]


def bar(done, total, width=28):
    filled = int(width * done / total) if total else 0
    return "#" * filled + "-" * (width - filled)


def row(path: Path):
    text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if path.name.startswith("e2e-"):
        msgs = [l for l in text if l.startswith(("OK ", "BAD"))]
        secs = [float(m.group(1)) for l in msgs if (m := re.search(r" ([0-9.]+)s ", l))]
        ok = sum(l.startswith("OK ") for l in msgs)
        extra = f"right so far {ok}/{len(msgs)}" if msgs else ""
    else:
        msgs = [l for l in text if re.match(r"s\d+-t\d+ ", l)]
        secs = [float(m.group(1)) for l in msgs if (m := re.search(r" ([0-9.]+)s", l))]
        extra = f"last: {msgs[-1].split()[0]}" if msgs else ""
    total = total_for(path.name) or len(msgs)
    done = len(msgs)
    finished = bool(summary_lines(path)) or (total and done >= total)
    avg = sum(secs) / len(secs) if secs else 0
    eta = (total - done) * avg
    status = "done" if finished else (f"ETA {eta / 60:.0f} min" if avg else "starting")
    age = time.time() - path.stat().st_mtime
    stale = "  (no new line for %d min)" % (age // 60) if not finished and age > 600 else ""
    pct = 100 * done / total if total else 0
    return (f"{path.name:28} [{bar(done, total)}] {done:3}/{total:<3} {pct:5.1f}%  avg {avg:5.1f}s  "
            f"{status:12} {extra}{stale}")


def main():
    while True:
        logs = [p for p in SP.glob("*.log") if (p.name.endswith("-run.log") or p.name.startswith("e2e-"))
                and time.time() - p.stat().st_mtime < RECENT]
        os.system("cls" if os.name == "nt" else "clear")
        print(f"Eval runs  ({time.strftime('%H:%M:%S')}, refreshes every 10 s, Ctrl-C to close)\n")
        if not logs:
            print("  no run in the last 3 hours")
        for p in sorted(logs, key=lambda p: p.stat().st_mtime):
            print(" ", row(p))
        judged = sorted(SP.glob("*.judge.txt"), key=lambda p: p.stat().st_mtime)[-3:]
        if judged:
            print("\nLatest judged results:")
            for p in judged:
                print(f"  {p.name}")
                for l in p.read_text(encoding="utf-8").splitlines()[:3]:
                    print("    " + l)
        sys.stdout.flush()
        time.sleep(10)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
