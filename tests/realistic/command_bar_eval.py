"""Command bar LLM fallback: the same typed updates on one or more models, graded in code.

Messages the rules already handle are dropped first, so only the model's part is measured. About 1,700
input tokens per message; 12 messages cost under $0.01 per model (Dec 2026). Run from the repo root:

  venv/bin/python tests/realistic/command_bar_eval.py gpt-4o-mini,gpt-6-luna tests/realistic/results/command-bar.json
"""
import json, os, sys, time
from datetime import date
from pathlib import Path
REPO = str(Path(__file__).resolve().parents[2]); MODELS = sys.argv[1].split(","); sys.path.insert(0, REPO); sys.path.insert(0, REPO + "/tests"); os.chdir(REPO)
from langchain_community.callbacks import get_openai_callback
from modules.services import llm as L
from modules.services.command_bar import interpret
from modules.services.template_planner import build_event
TODAY = date(2026, 12, 2)
BASE = build_event("wedding_north", date(2027, 4, 18), guests=250, budget_text="300tr", today=TODAY)
def ev(): return BASE.model_copy(deep=True)
NAMES = {t.id: t.title for t in BASE.tasks} | {m.id: m.title for m in BASE.money_lines}
# (text, expected ops [(op, id or None, {field: value})]) ; [] means a question back / not understood
CASES = [
 ("anh Tuan lo vu xe cuoi nhe", [("assign_task", "Dat xe cuoi", {"owner_name": "Tuan"})]),
 ("ben chup hinh lay 28 cu, chot roi", [("set_planned_amount", "Chup anh cuoi va quay phim", {"amount": 28000000})]),
 ("nhan cuoi mua o PNJ", [("set_vendor", "Nhan cuoi", {"vendor": "PNJ"})]),
 ("thiep in xong roi, gui luon roi", [("set_task_status", "In thiep moi", {}), ("set_task_status", "Gui thiep moi", {})]),
 ("vu MC ban nhac de cuoi thang 2 lam", [("set_task_due", "Dat MC va ban nhac", {})]),
 ("co dau muon them buoi thu vay", [("add_task", None, {})]),
 ("thoi khoi lai mat", [("remove_task", "lai mat", {})]),
 ("ong ba noi cho 20 trieu", [("add_money_line", None, {"amount": 20000000})]),
 ("tien xe het 6 tr, tra du roi", [("record_payment", "Xe cuoi", {"amount": 6000000})]),
 ("cuoi doi qua thang 5, mung 2/5", [("shift_event_date", None, {})]),
 ("nha hang Riverside nhe, coc 30 trieu", [("set_vendor", "Tiec cuoi", {"vendor": "Riverside"}), ("record_payment", "Tiec cuoi", {"amount": 30000000})]),
 ("trang tri giam con 15tr thoi", [("set_planned_amount", "Trang tri", {"amount": 15000000})]),
 ("Lan phu trach thiep moi ca in lan gui", [("assign_task", "In thiep moi", {}), ("assign_task", "Gui thiep moi", {})]),
 ("cai do lam sau", []),
 ("bao nhieu viec chua xong?", []),
 ("ok", []),
]
def grade(r, exp):
    if not exp: return r["status"] == "not_understood"
    if r["status"] == "not_understood" or not r["options"]: return False
    ops = r["options"][0]["ops"]
    for op, tid, fields in exp:
        hit = [o for o in ops if o["op"] == op and (tid is None or any(tid in NAMES.get(o.get(k) or "", "") for k in ("task_id", "money_line_id")))
               and all(str(v).lower() in str(o.get(k, "")).lower() for k, v in fields.items())]
        if not hit: return False
    return True
reach = [c for c in CASES if interpret(ev(), c[0], today=TODAY, llm=None)["status"] == "not_understood"]
print(f"{len(reach)}/{len(CASES)} reach the model; caught by rules:", [c[0] for c in CASES if c not in reach], flush=True)
out = {}
for m in MODELS:
    model = L.chat_model(m, temperature=0, role="fast"); right = 0; rows = []; t0 = time.time()
    with get_openai_callback() as cb:
        for text, exp in reach:
            r = interpret(ev(), text, today=TODAY, llm=model); ok = grade(r, exp); right += ok
            rows.append({"text": text, "ok": ok, "status": r["status"], "ops": [o["ops"] for o in r["options"]], "msg": r.get("message"), "problems": r.get("problems")})
    print(f"{m}: {right}/{len(reach)} right, {time.time()-t0:.0f}s, in={cb.prompt_tokens} out={cb.completion_tokens}", flush=True)
    for x in rows:
        if not x["ok"]: print("   MISS", x["text"], "->", x["status"], [[(o["op"], NAMES.get(o.get("task_id") or o.get("money_line_id") or "", ""), {k: v for k, v in o.items() if k not in ("op", "task_id", "money_line_id", "link_id", "owner_kind")}) for o in g] for g in x["ops"]], x["msg"], x["problems"])
    out[m] = rows
json.dump(out, open(sys.argv[2], "w"), ensure_ascii=False, indent=1)
