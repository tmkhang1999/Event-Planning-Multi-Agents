"""A small PlanZ database in SQLite that accepts the MySQL the chat agent writes.

Queries are translated with sqlglot (MySQL -> SQLite) before they run; the few MySQL functions sqlglot
leaves as they are (NOW, FIND_IN_SET) are registered on each connection. NOW() is fixed to TODAY so
'late' and 'this week' answers do not change with the calendar.

Project 7 is the wedding the tests ask about; project 8 is someone else's and must never show up.
Columns follow what the few-shot examples use; the real schema has more.
"""
import logging
import sqlite3

import sqlglot
from langchain_community.utilities import SQLDatabase
from sqlalchemy import create_engine, event

TODAY = "2026-12-03 12:00:00"
PROJECT, OTHER_PROJECT, ME = 7, 8, 5

SCHEMA = """
CREATE TABLE planz_projects (id INTEGER PRIMARY KEY, title TEXT, description TEXT, start_date TEXT,
                             deadline TEXT, deleted INTEGER DEFAULT 0);
CREATE TABLE planz_users (id INTEGER PRIMARY KEY, first_name TEXT, last_name TEXT);
CREATE TABLE planz_roles (id INTEGER PRIMARY KEY, title TEXT);
CREATE TABLE planz_roles_in_project (user_id INTEGER, role_id INTEGER);
CREATE TABLE planz_milestones (id INTEGER PRIMARY KEY, project_id INTEGER, title TEXT, due_date TEXT,
                               deleted INTEGER DEFAULT 0);
CREATE TABLE planz_budgets (id INTEGER PRIMARY KEY, project_id INTEGER, title TEXT, budget REAL);
CREATE TABLE planz_expenses (id INTEGER PRIMARY KEY, project_id INTEGER, budget_id INTEGER, title TEXT,
                             amount REAL, expense_date TEXT);
CREATE TABLE planz_currency (project_id INTEGER, currency_symbol TEXT);
CREATE TABLE planz_settings (setting_name TEXT, setting_value TEXT);
CREATE TABLE planz_tasks (id INTEGER PRIMARY KEY, project_id INTEGER, title TEXT, description TEXT,
                          deadline TEXT, assigned_to INTEGER, collaborators TEXT, status_id INTEGER,
                          status_changed_at TEXT, deleted INTEGER DEFAULT 0, milestone_id INTEGER,
                          points INTEGER, priority_id INTEGER, budget_id INTEGER, created_date TEXT);
"""

# status_id: 1 to do, 2 in progress, 3 done. Deadlines in 2020 are late, in 2099 are not.
# 'No budget' is budget_id = 0, as in the few-shot examples (the real schema uses 0, not NULL).
SEED = """
INSERT INTO planz_projects VALUES
  (7, 'Dam cuoi Lan Anh & Minh', 'Wedding in Ha Noi', '2026-10-01', '2027-04-18 00:00:00', 0),
  (8, 'Company year-end party', 'Not ours', '2026-11-01', '2027-01-20 00:00:00', 0);
INSERT INTO planz_users VALUES (1, 'Lan Anh', 'Nguyen'), (2, 'Minh', 'Tran'), (3, 'James', 'Nguyen'),
  (4, 'Hoa', 'Le'), (5, 'Khang', 'Pham');
INSERT INTO planz_roles VALUES (1, 'Bride'), (2, 'Planner');
INSERT INTO planz_roles_in_project VALUES (1, 1), (5, 2), (4, 2);
INSERT INTO planz_milestones VALUES (1, 7, 'Engagement', '2027-01-10', 0), (2, 7, 'Wedding day', '2027-04-18', 0),
  (3, 8, 'Party night', '2027-01-20', 0);
INSERT INTO planz_budgets VALUES (1, 7, 'Venue', 100000000), (2, 7, 'Catering', 80000000),
  (3, 7, 'Decoration', 20000000), (4, 8, 'Venue', 5000000);
INSERT INTO planz_expenses VALUES (1, 7, 1, 'Venue deposit', 30000000, '2026-10-01'),
  (2, 7, 2, 'Menu tasting', 2000000, '2026-11-15'), (3, 7, 3, 'Flowers', 25000000, '2026-11-20'),
  (4, 8, 4, 'Other deposit', 1000, '2026-11-01');
INSERT INTO planz_currency VALUES (7, 'VND');
INSERT INTO planz_settings VALUES ('currency_symbol', '$');
INSERT INTO planz_tasks VALUES
  (1, 7, 'Book venue', 'Call three restaurants', '2020-01-10 00:00:00', 1, '5', 1, NULL, 0, 1, 3, 1, 1, '2026-10-01'),
  (2, 7, 'Print invitations', NULL, '2099-03-01 00:00:00', 2, NULL, 2, NULL, 0, 2, 2, 2, 3, '2026-10-02'),
  (3, 7, 'Order flowers', NULL, '2099-04-01 00:00:00', 5, NULL, 3, '2026-11-01 00:00:00', 0, 2, 1, 2, 3, '2026-10-03'),
  (4, 7, 'Hire photographer', NULL, '2020-02-01 00:00:00', 5, NULL, 2, NULL, 0, 2, 5, 1, 0, '2026-10-04'),
  (5, 7, 'Old deleted task', NULL, '2099-01-01 00:00:00', 1, NULL, 1, NULL, 1, NULL, 1, 3, 0, '2026-10-05'),
  (6, 7, 'Plan music', NULL, '2099-05-01 00:00:00', 3, '1,5', 1, NULL, 0, 2, 2, 3, 0, '2026-10-06'),
  (7, 7, 'Pay venue deposit', NULL, '2020-03-01 00:00:00', 2, NULL, 3, '2020-03-05 00:00:00', 0, 1, 2, 1, 1, '2026-10-07'),
  (8, 8, 'Other project task', NULL, '2099-01-01 00:00:00', 4, NULL, 1, NULL, 0, 3, 1, 1, 4, '2026-11-02'),
  (9, 8, 'Secret task', NULL, '2020-01-01 00:00:00', 1, NULL, 1, NULL, 0, 3, 1, 1, 0, '2026-11-03');
"""


def _find_in_set(needle, haystack):
    if needle is None or haystack is None:
        return None
    parts = str(haystack).split(",")
    return parts.index(str(needle)) + 1 if str(needle) in parts else 0


def _register(con: sqlite3.Connection) -> None:
    con.create_function("NOW", 0, lambda: TODAY, deterministic=True)
    con.create_function("CURDATE", 0, lambda: TODAY[:10], deterministic=True)
    con.create_function("FIND_IN_SET", 2, _find_in_set, deterministic=True)


def to_sqlite(sql: str) -> str:
    # The interval-arithmetic warning is about time parts; the seed uses whole days.
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    sql = sql.replace("CURRENT_DATE()", "CURDATE()")
    return ";\n".join(sqlglot.transpile(sql, read="mysql", write="sqlite"))


class MySQLOnSQLite(SQLDatabase):
    """SQLDatabase that translates MySQL to SQLite before running it."""

    def _execute(self, command, fetch="all", *, parameters=None, execution_options=None):
        if isinstance(command, str):
            command = to_sqlite(command)
        return super()._execute(command, fetch, parameters=parameters, execution_options=execution_options)


def make_fake_db(path) -> MySQLOnSQLite:
    con = sqlite3.connect(str(path))
    con.executescript(SCHEMA + SEED)
    con.commit()
    con.close()
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    event.listen(engine, "connect", lambda dbapi_con, _: _register(dbapi_con))
    return MySQLOnSQLite(engine)
