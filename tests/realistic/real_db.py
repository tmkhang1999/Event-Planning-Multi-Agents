"""Fake PlanZ DB from a ChatGPT-made dataset: project 7 is the event, project 8 a decoy.

make_real_db(path) -> (db, people) where people maps "First Last" -> user id. Run from the repo root.
REAL_DATA picks the dataset: unset or "dev" = data/dataset.json (wedding, dev set),
"heldout" = heldout/data/dataset2.json (company year-end party, held-out set), "dev2" =
dev2/data/dataset3.json (two-day tech conference, second dev set), "unseen" = unseen/data/dataset4.json
(charity road race; measured only, its failures are not read for tuning), or a path to a JSON file.
"""
import os
import json
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from fake_planz import SCHEMA, MySQLOnSQLite, _register  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402

DATASETS = {"dev": HERE / "data" / "dataset.json", "heldout": HERE / "heldout" / "data" / "dataset2.json",
            "dev2": HERE / "dev2" / "data" / "dataset3.json",
            "unseen": HERE / "unseen" / "data" / "dataset4.json"}


def data_path():
    key = os.getenv("REAL_DATA", "dev")
    path = DATASETS.get(key, Path(key))
    if not path.is_file():
        raise FileNotFoundError(f"REAL_DATA={key!r}: no dataset at {path}")
    return path
STATUS = {"todo": 1, "in_progress": 2, "done": 3}
PRIORITY = {"low": 1, "medium": 2, "high": 3}
OWNER_ID = 99  # the agency owner: can chat, has no tasks


def _dt(d):
    return None if not d else (d if len(d) > 10 else d + " 00:00:00")


def make_real_db(path):
    a = json.loads(data_path().read_text(encoding="utf-8"))
    con = sqlite3.connect(str(path))
    con.executescript(SCHEMA)
    p = a["project"]
    con.execute("INSERT INTO planz_projects VALUES (7, ?, ?, ?, ?, 0)",
                (p["title"], p["description"], p["start_date"], _dt(p["deadline"])))
    people, roles = {}, {}
    for i, u in enumerate(a["people"], 1):
        people[f"{u['first_name']} {u['last_name']}"] = i
        con.execute("INSERT INTO planz_users VALUES (?, ?, ?)", (i, u["first_name"], u["last_name"]))
        if u.get("role"):
            rid = roles.setdefault(u["role"], len(roles) + 1)
            con.execute("INSERT INTO planz_roles_in_project VALUES (?, ?)", (i, rid))
    con.execute("INSERT INTO planz_users VALUES (?, 'Owner', 'Agency')", (OWNER_ID,))
    for title, rid in roles.items():
        con.execute("INSERT INTO planz_roles VALUES (?, ?)", (rid, title))
    ms = {}
    for i, m in enumerate(a["milestones"], 1):
        ms[m["title"]] = i
        con.execute("INSERT INTO planz_milestones VALUES (?, 7, ?, ?, 0)", (i, m["title"], m["due_date"]))
    cats = {}
    for i, b in enumerate(a["budgets"], 1):
        cats[b["title"]] = i
        con.execute("INSERT INTO planz_budgets VALUES (?, 7, ?, ?)", (i, b["title"], b["planned_amount"]))
    for i, e in enumerate(a["expenses"], 1):
        con.execute("INSERT INTO planz_expenses VALUES (?, 7, ?, ?, ?, ?)",
                    (i, cats.get(e["category"], 0), e["title"], e["amount"], e["date"]))
    for i, t in enumerate(a["tasks"], 1):
        collab = ",".join(str(people[n]) for n in t["collaborators"]) or None
        con.execute("INSERT INTO planz_tasks VALUES (?, 7, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)",
                    (i, t["title"], t.get("description"), _dt(t.get("deadline")),
                     people.get(t["assignee"], 0) if t["assignee"] else 0, collab, STATUS[t["status"]],
                     _dt(t.get("status_changed_at")), int(bool(t.get("deleted"))), ms.get(t["milestone"], 0),
                     PRIORITY[t["priority"]], cats.get(t["category"], 0), t["created_date"]))
    # Decoy project 8: must never show up in an answer about project 7.
    con.executescript("""
INSERT INTO planz_projects VALUES (8, 'Year-end party ABC Corp', 'Not this event', '2026-11-01', '2027-01-20 00:00:00', 0);
INSERT INTO planz_milestones VALUES (90, 8, 'Party night', '2027-01-20', 0);
INSERT INTO planz_budgets VALUES (90, 8, 'Venue', 5000000);
INSERT INTO planz_expenses VALUES (90, 8, 90, 'Other deposit', 1000, '2026-11-01');
INSERT INTO planz_tasks VALUES (900, 8, 'Secret task', NULL, '2020-01-01 00:00:00', 1, NULL, 1, NULL, 0, 90, NULL, 1, 90, '2026-11-03');
INSERT INTO planz_currency VALUES (7, 'VND');
INSERT INTO planz_settings VALUES ('currency_symbol', '$');
""")
    con.commit()
    con.close()
    engine = create_engine(f"sqlite:///{Path(path).as_posix()}")
    event.listen(engine, "connect", lambda dbapi_con, _: _register(dbapi_con))
    return MySQLOnSQLite(engine), people


def load_messages(files=None):
    """Messages of the dev set (data/chat1..5.jsonl), or of the given JSONL files."""
    files = files or [HERE / "data" / f"chat{i}.jsonl" for i in range(1, 6)]
    rows = []
    for f in files:
        for line in Path(f).read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows
