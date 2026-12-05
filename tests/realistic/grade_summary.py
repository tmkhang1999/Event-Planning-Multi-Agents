"""Summary of a run graded by hand: rows_ok matches count as right. Usage: claude_summary.py <out.json> <grades.json>"""
import json, sys
d = json.load(open(sys.argv[1])); g = json.load(open(sys.argv[2]))
for o in d:
    o["grade"] = "right" if o.get("rows_ok") else g.get(o["id"], "MISSING")
miss = [o["id"] for o in d if o["grade"] == "MISSING"]
if miss:
    print("missing", miss)
def line(name, sel):
    if sel:
        n = len(sel); r = sum(o["grade"] == "right" for o in sel); p = sum(o["grade"] == "partial" for o in sel)
        print(f"  {name:22} right {r}/{n} ({r / n:.0%})  partial {p}  wrong {n - r - p}")
line("all", d)
for k in ("simple", "hard", "follow_up", "ambiguous", "out_of_scope", "noise"):
    line(k, [o for o in d if o["kind"] == k])
for lang in ("vi", "vi_no_diacritics", "en", "mixed"):
    line(lang, [o for o in d if o["lang"] == lang])
data = [o for o in d if o["kind"] in ("simple", "hard", "follow_up")]
line("fixed query", [o for o in data if o["tool"]]); line("text-to-SQL", [o for o in data if not o["tool"]])
json.dump(d, open(sys.argv[1], "w"), ensure_ascii=False, indent=1, default=str)
