"""Compare the two held-out answer keys before the set is used.

  python tests/realistic/heldout/compare_keys.py <refs.json> <answer_key.jsonl>
refs.json: rows of the reference SQL (gen_refs.py, written from "wants"). answer_key.jsonl: the blind key of
step 6 (written from the message alone). A message agrees when the two list the same number of rows and every
key row has a value found in the reference rows (a title, a name, a number). The rest is printed for a person
to check; a disagreement is often a second fair reading, which then goes into the reference as alt_sql.
"""
import json
import re
import sys
from pathlib import Path


def norm(v) -> str:
    s = str(v if v is not None else "").strip().lower()
    if re.fullmatch(r"[\d.,]+", s):
        s = re.sub(r"[.,]0+$", "", s).replace(",", "")
    return s[:10] if re.match(r"\d{4}-\d{2}-\d{2}", s) else s


def cells(rows) -> set:
    return {norm(c) for r in rows or [] for c in r if norm(c)}


def row_hit(key_row, ref_cells) -> bool:
    return any(norm(c) in ref_cells for c in key_row)


def compare(ref, key) -> str:
    """'' when the keys agree, else a short reason."""
    if ref is None:
        return "" if key["reply_type"] not in ("answer", "answer_with_assumption") else "key answers, no reference"
    if ref.get("error"):
        return f"reference SQL failed: {ref['error']}"
    if ref.get("answerable") is False:
        return "" if key["reply_type"] == "not_stored" else "reference says not answerable, key answers"
    if key["reply_type"] not in ("answer", "answer_with_assumption"):
        return f"key says {key['reply_type']}, reference has rows"
    kr = key.get("key_rows") or []
    for name in ("rows", "alt_rows"):
        rows = ref.get(name)
        if rows is None:
            continue
        rc = cells(rows)
        missed = [r for r in kr if not row_hit(r, rc)]
        # a count or a total is one reference row; a key may spell the same answer over several rows
        same_size = len(rows) == len(kr) or len(rows) <= 1 or len(kr) <= 1
        if not missed and same_size:
            return ""
    rows = ref.get("rows") or []
    missed = [r for r in kr if not row_hit(r, cells(rows))]
    return f"rows {len(rows)} vs key {len(kr)}; key rows not in reference: {missed[:4]}"


def main(refs_path, key_path):
    refs = json.loads(Path(refs_path).read_text(encoding="utf-8"))
    keys = {}
    for line in Path(key_path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            k = json.loads(line)
            keys[k["id"]] = k
    bad = 0
    for m in refs:
        key = keys.get(m["id"])
        if key is None:
            print(m["id"], "NO KEY")
            bad += 1
            continue
        why = compare(m.get("ref"), key)
        if why:
            bad += 1
            print(f"{m['id']} [{m['kind']}] {m['text'][:70]}\n    {why}")
    print(f"{len(refs) - bad}/{len(refs)} agree; {bad} to check by hand")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
