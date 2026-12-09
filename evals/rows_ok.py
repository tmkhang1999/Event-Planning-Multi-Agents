"""Add rows_ok (rows match the reference) to a run file, with no model call. Usage: rows_ok.py <out.json>"""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from real_db import make_real_db  # noqa: F401  (puts tests/ on the path)
from test_sql_gold import count_named, rows_match
p = Path(sys.argv[1]); d = json.loads(p.read_text(encoding="utf-8"))
for o in d:
    ref = o.get("ref") or {}
    if ref.get("rows") is not None and o["kind"] in ("simple", "hard", "follow_up"):
        o["rows_ok"] = rows_match(ref["rows"], o["rows"])[0] or count_named(ref["rows"], o["rows"]) or bool(ref.get("alt_rows") and rows_match(ref["alt_rows"], o["rows"])[0])
    else:
        o["rows_ok"] = None
p.write_text(json.dumps(d, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
print(sum(o["rows_ok"] is True for o in d), "auto right of", len(d))
