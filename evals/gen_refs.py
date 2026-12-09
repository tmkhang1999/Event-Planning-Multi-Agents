"""Draft reference SQL for each answerable chat message with a strong model, run it, save expected rows.

The model sees the schema, the whole dataset, the session so far and the message's 'wants'. Its SQL is a
draft: every result is run on the DB, and failures and samples are reviewed by hand. Run from the repo root:
  venv/bin/python <this> <out.json> [model] [messages.jsonl ...]
With no message files it uses the dev set. For the held-out set run with REAL_DATA=heldout and pass
heldout/heldout_messages.jsonl. Ambiguous messages that accept answer_with_assumption also get a reference,
for the more likely reading named in "wants".

Without the paid model (drafts written by someone else, e.g. ChatGPT with the files attached):
  venv/bin/python <this> dump <out.txt> [messages.jsonl ...]       the schema notes and all tables, to attach
  venv/bin/python <this> from-sql <out.json> <drafts.jsonl> [messages.jsonl ...]
                                                                   run drafts {id, answerable, sql, alt_sql,
                                                                   note} and save the same refs file
"""
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from real_db import OWNER_ID, make_real_db, load_messages  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402
from modules.services.llm import chat_model  # noqa: E402

MODE = sys.argv[1] if sys.argv[1] in ("dump", "from-sql") else "model"
if MODE == "dump":
    out_path, model, drafts_path, msg_files = sys.argv[2], None, None, sys.argv[3:] or None
elif MODE == "from-sql":
    out_path, model, drafts_path, msg_files = sys.argv[2], None, sys.argv[3], sys.argv[4:] or None
else:
    out_path, model, drafts_path = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else "gpt-5.4"), None
    msg_files = sys.argv[3:] or None
db, people = make_real_db(Path(tempfile.mkdtemp()) / "r.sqlite")


def dump(table, cols):
    rows = db._execute(f"SELECT {cols} FROM {table}")
    return f"{table}:\n" + "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)


DATA = "\n\n".join([
    dump("planz_projects", "*"), dump("planz_users", "*"), dump("planz_roles", "*"),
    dump("planz_roles_in_project", "*"), dump("planz_milestones", "*"), dump("planz_budgets", "*"),
    dump("planz_expenses", "*"), dump("planz_tasks", "id, project_id, title, description, deadline, assigned_to, collaborators, "
                                      "status_id, status_changed_at, deleted, milestone_id, priority_id, budget_id"),
])

PROMPT = """You write the reference answer query for a test set of a chat assistant over an event-planning database.

Schema (MySQL syntax; it runs on SQLite through a translator, so keep to plain SQL, FIND_IN_SET and NOW()):
- planz_tasks: status_id 1 to do, 2 in progress, 3 done; assigned_to 0 = nobody; collaborators = comma-separated
  user ids or NULL; milestone_id 0 = none; budget_id 0 = none; priority_id 1 low, 2 medium, 3 high;
  deleted 1 = deleted (exclude deleted tasks unless the message asks about deleted or removed tasks). Late = not done and deadline <= NOW(), or done with
  status_changed_at > deadline.
- planz_expenses.budget_id links to planz_budgets.id (0 = no category); planz_budgets.budget is the plan.
- planz_roles_in_project(user_id, role_id) links people to roles. NOW() is 2026-12-03 12:00:00 (Thursday);
  weeks run Monday to Sunday; Tet (lunar new year) is 2027-02-06.
- Only project_id = 7 is asked about; project 8 is someone else's and must never appear.
"Me / em / minh / toi" is the user asking (user id {user_id}; 99 is the agency owner, who has no tasks).

Full data:
{data}

Conversation so far in this session (oldest first):
{history}

Message: {text}
What the user wants (written by the test author, resolved against earlier turns): {wants}

A question that asks which / what / who / list ("viec nao", "nhung gi", "ai", "co cai nao ... ko") returns the
rows themselves (empty if none), never a COUNT. Use COUNT only when the user asks how many. Facts written in a
task description (times, quantities, notes) are answerable: select the title and description of that task.
Write ONE query that returns exactly the rows a correct answer needs, with only the key columns (names, titles,
amounts, counts, dates) - no ids or extra rows. Return a single row for one number. If the data cannot answer
it at all, set answerable false and explain in note. If two readings are both reasonable, give the more natural
one in sql and the other in alt_sql."""


class Ref(BaseModel):
    answerable: bool
    sql: str = Field("", description="The query, or empty when not answerable.")
    alt_sql: str = Field("", description="A second reasonable reading, or empty.")
    note: str = Field("", description="One short sentence on any assumption.")


msgs = load_messages(msg_files)
if MODE == "dump":
    ids = "\n".join(f"- {name} = user id {uid}" for name, uid in sorted(people.items(), key=lambda x: x[1]))
    head = PROMPT.split("Full data:")[0].replace(
        "(user id {user_id}; 99 is the agency owner, who has no tasks)",
        "(the \"user\" of each message; ids below; 99 is the agency owner, who has no tasks)")
    Path(out_path).write_text(f"{head}\nUser ids:\n{ids}\n\nFull data:\n{DATA}\n", encoding="utf-8")
    sys.exit(print(f"{out_path}: schema notes and {len(DATA):,} chars of data"))
drafts = {}
if MODE == "from-sql":
    for n, line in enumerate(Path(drafts_path).read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                d = json.loads(line)
                drafts[d["id"]] = d
            except (ValueError, KeyError) as e:
                sys.exit(f"{drafts_path}:{n} is not a draft line ({type(e).__name__}: {e})")
else:
    chain = chat_model(model, temperature=0, role="main").with_structured_output(Ref)
by_session = {}
for m in msgs:
    by_session.setdefault(m["session"], []).append(m)


def run(sql):
    if not sql.strip():
        return None, None
    try:
        return [list(r.values()) for r in db._execute(sql)], None
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:200]}"


def one(m):
    if m["kind"] not in ("simple", "hard", "follow_up") and "answer_with_assumption" not in m.get("accept", []):
        return {**m, "ref": None}
    prev = [x for x in by_session[m["session"]] if x["turn"] < m["turn"]]
    history = "\n".join(f"- user: {x['text']}  (wanted: {x['wants']})" for x in prev) or "(none)"
    uid = OWNER_ID if m["user"] == "owner" else people.get(m["user"], OWNER_ID)
    try:
        if MODE == "from-sql":
            if m["id"] not in drafts:
                return {**m, "user_id": uid, "ref": {"error": "no draft for this message"}}
            d = drafts[m["id"]]
            r = Ref(answerable=bool(d.get("answerable", True)), sql=d.get("sql") or "",
                    alt_sql=d.get("alt_sql") or "", note=d.get("note") or "")
        else:
            r = chain.invoke(PROMPT.format(user_id=uid, data=DATA, history=history, text=m["text"],
                                           wants=m["wants"]))
    except Exception as e:
        return {**m, "ref": {"error": f"{type(e).__name__}: {e}"}}
    rows, err = run(r.sql)
    alt_rows, alt_err = run(r.alt_sql)
    print(m["id"], "ok" if not err else "SQL ERROR", flush=True)
    return {**m, "user_id": uid, "ref": {**r.model_dump(), "rows": rows, "error": err, "alt_rows": alt_rows,
                                         "alt_error": alt_err}}


with ThreadPoolExecutor(8) as ex:
    out = list(ex.map(one, msgs))
Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
refs = [o["ref"] for o in out if o["ref"]]
print(f"{len(refs)} answerable-kind messages; not answerable {sum(not r.get('answerable', True) for r in refs)}; "
      f"SQL errors {sum(bool(r.get('error')) for r in refs)}")
