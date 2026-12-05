"""Compact view of answers to grade by hand: skips rows_ok matches (auto right). Usage: grade_dump.py <out.json> [start] [n]"""
import html, json, re, sys
d = json.load(open(sys.argv[1]))
sess = {}
for x in d:
    sess.setdefault(x["session"], []).append(x)
todo = [x for x in d if not x.get("rows_ok")]
a, n = int(sys.argv[2]) if len(sys.argv) > 2 else 0, int(sys.argv[3]) if len(sys.argv) > 3 else 1000
for x in todo[a:a + n]:
    hist = " / ".join(y["text"] for y in sess[x["session"]] if y["turn"] < x["turn"])[-200:]
    ref = x.get("ref") or {}
    if ref.get("answerable") is False:
        r = "NOT ANSWERABLE: " + str(ref.get("note"))[:150]
    elif ref.get("rows") is not None:
        r = json.dumps(ref["rows"], ensure_ascii=False)[:450]
    else:
        r = "-"
    ans = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x["answer"]))).strip()[:420]
    print(f"## {x['id']} [{x['kind']}] H: {hist}\nQ: {x['text']}\nW: {x['wants'][:160]}\nR: {r}\nA: {ans}\n")
print(f"({len(todo)} to grade, {len(d) - len(todo)} auto right)", file=sys.stderr)
