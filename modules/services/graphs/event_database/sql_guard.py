"""Checks on model-written SQL before it reaches the PlanZ database.

The prompt asks for read-only queries scoped to one project; this module makes sure in code. A query runs
only if it parses as one MySQL SELECT (CTEs allowed), touches only the allowed tables, calls no dangerous
function, and filters on the request's project id (and no other). A LIMIT is added when missing.
What fails goes back to the model as exact feedback, like the schedule and budget checks.

Limits: tables without a project_id column (users, currency, settings) can still be read across projects
when they are joined; the database user should be read-only as the last line of defence.
"""
import json
import logging
from typing import Iterable, List

import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)

MAX_ROWS = 50
GUARD_CHECKS = ("parse_error", "multiple_statements", "not_select", "forbidden_operation", "unknown_table",
                "forbidden_function", "no_project_filter", "wrong_project")
_FORBIDDEN_FUNCTIONS = {"sleep", "benchmark", "load_file", "get_lock", "release_lock", "sys_exec", "sys_eval"}
# Node types that write, lock or leave the database; looked up by name so a sqlglot rename does not crash.
_FORBIDDEN_NODES = tuple(getattr(exp, n) for n in ("Insert", "Update", "Delete", "Drop", "Create", "Alter",
                                                     "Command", "Into", "Merge", "TruncateTable", "Lock",
                                                     "Grant", "Set", "Use") if hasattr(exp, n))
_QUERY_NODES = tuple(getattr(exp, n) for n in ("Select", "SetOperation", "Union", "Subquery") if hasattr(exp, n))


def parse_project_id(value) -> int:
    """A positive integer, from an int or a string of digits. Anything else raises ValueError."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"project id must be a positive integer, got {value!r}")
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise ValueError(f"project id must be a positive integer, got {value!r}")
    if number <= 0:
        raise ValueError(f"project id must be a positive integer, got {value!r}")
    return number


def _problem(check: str, detail: str) -> dict:
    return {"check": check, "detail": detail}


def _literal(node) -> str | None:
    return str(node.this) if isinstance(node, exp.Literal) else None


def _under_or(node) -> bool:
    """True if an OR sits between the predicate and its WHERE/ON: 'project_id = 7 OR 1 = 1' does not scope."""
    parent = node.parent
    while parent is not None and not isinstance(parent, (exp.Where, exp.Join, exp.Select)):
        if isinstance(parent, exp.Or):
            return True
        parent = parent.parent
    return False


def _scope_problems(tree, project_id: int, real_tables: set) -> List[dict]:
    project_aliases = {t.alias_or_name for t in tree.find_all(exp.Table) if t.name == "planz_projects"}

    def is_scope_column(node) -> bool:
        if not isinstance(node, exp.Column):
            return False
        if node.name == "project_id":
            return True
        return node.name == "id" and (node.table in project_aliases or
                                      (not node.table and real_tables == {"planz_projects"}))

    problems, scoped, loose = [], False, []
    for pred in tree.find_all(exp.EQ, exp.In):
        if isinstance(pred, exp.EQ):
            pairs = [(pred.left, pred.right), (pred.right, pred.left)]
            values = [_literal(other) for col, other in pairs if is_scope_column(col) and _literal(other) is not None]
        else:
            values = [_literal(v) for v in pred.expressions] if is_scope_column(pred.this) else []
            values = [v for v in values if v is not None]
        for v in values:
            if v.strip() != str(project_id):
                problems.append(_problem("wrong_project", f"filters on project {v}, but this chat is about project "
                                                          f"{project_id}: {pred.sql(dialect='mysql')}"))
            elif _under_or(pred):
                loose.append(pred.sql(dialect="mysql"))
            elif not (isinstance(pred, exp.In) and len(values) > 1):
                scoped = True
    if loose and not problems:
        # A filter under OR lets rows of other projects through, even if a subquery elsewhere is scoped.
        problems.append(_problem("no_project_filter", f"'{loose[0]}' sits inside an OR, so rows of other projects "
                                                      f"can match; put the OR part in parentheses and AND it with "
                                                      f"'project_id = {project_id}'"))
    elif not scoped and not problems:
        problems.append(_problem("no_project_filter", f"add 'project_id = {project_id}' (or planz_projects.id = "
                                                      f"{project_id}) to the WHERE clause, joined with AND"))
    return problems


def check_sql(sql: str, *, project_id: int, allowed_tables: Iterable[str], max_rows: int = MAX_ROWS) -> dict:
    """Returns {ok, sql, problems, added_limit}. sql is the text to run: the input without a trailing
    semicolon, plus 'LIMIT max_rows' when the outer query has none."""
    text = (sql or "").strip().rstrip(";").rstrip()
    result = {"ok": False, "sql": text, "problems": [], "added_limit": False}
    problems = result["problems"]
    if not text:
        problems.append(_problem("parse_error", "the query is empty"))
        return result
    try:
        trees = [t for t in sqlglot.parse(text, read="mysql") if t is not None]
    except Exception as e:  # sqlglot raises ParseError or TokenError
        problems.append(_problem("parse_error", f"not valid MySQL: {str(e).splitlines()[0][:200]}"))
        return result
    if len(trees) != 1:
        problems.append(_problem("multiple_statements" if trees else "parse_error",
                                 f"expected one statement, got {len(trees)}"))
        return result
    tree = trees[0]
    if not isinstance(tree, _QUERY_NODES):
        problems.append(_problem("not_select", f"only SELECT queries may run, got {type(tree).__name__.upper()}"))
        return result

    for node in tree.find_all(*_FORBIDDEN_NODES):
        problems.append(_problem("forbidden_operation", f"{type(node).__name__.upper()} is not allowed in a "
                                                        f"read-only query"))
    for func in tree.find_all(exp.Func):
        name = (func.name if isinstance(func, exp.Anonymous) else func.sql_name()).lower()
        if name in _FORBIDDEN_FUNCTIONS:
            problems.append(_problem("forbidden_function", f"function {name.upper()} is not allowed"))

    allowed = set(allowed_tables)
    cte_names = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
    real_tables = set()
    for table in tree.find_all(exp.Table):
        qualified = ".".join(p for p in (table.catalog, table.db, table.name) if p)
        if not table.db and not table.catalog and table.name in cte_names:
            continue
        if table.db or table.catalog or table.name not in allowed:
            problems.append(_problem("unknown_table", f"table '{qualified}' is not allowed; use only: "
                                                      f"{', '.join(sorted(allowed))}"))
        else:
            real_tables.add(table.name)

    problems.extend(_scope_problems(tree, project_id, real_tables))
    if problems:
        return result
    if tree.args.get("limit") is None:
        # New line: a trailing '-- comment' must not swallow the LIMIT.
        result["sql"] = f"{text}\nLIMIT {max_rows}"
        result["added_limit"] = True
    result["ok"] = True
    return result


def cut_rows(rows, max_chars: int = 12_000):
    """Keep whole rows until their JSON passes max_chars. Returns (rows, note); note is None if nothing was cut."""
    if not isinstance(rows, list):
        return rows, None
    kept, size = [], 0
    for row in rows:
        size += len(json.dumps(row, ensure_ascii=False, default=str))
        if size > max_chars and kept:
            break
        kept.append(row)
    if len(kept) == len(rows):
        return rows, None
    note = f"Showing the first {len(kept)} of {len(rows)} rows; the rest were cut to fit."
    logger.info("Answer rows cut: %s", note)
    return kept, note
