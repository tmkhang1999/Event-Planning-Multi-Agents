"""Checks on model-written SQL before it reaches the PlanZ database.

The prompt asks for read-only queries scoped to one project; this module makes sure in code, in two steps.

1. Refuse. A query runs only if it parses as one MySQL SELECT (CTEs allowed), touches only the allowed
   tables, calls no function that leaves the data (files, locks, server and account details, variables) and
   names no other project. What fails goes back to the model as exact feedback.
2. Rewrite. Every table the query reads is replaced by a view of that table limited to this project
   (SCOPE below): `planz_tasks t` becomes `(SELECT * FROM planz_tasks WHERE project_id = 7) AS t`. The
   scope therefore does not depend on how the model wrote its WHERE clause: a filter under NOT or OR, a
   second UNION branch, a self-join or a subquery can only see this project's rows. The text that runs is
   generated from the parsed tree without comments, so what was checked is what runs (MySQL executes the
   content of /*! ... */ comments, which a parser reads as a comment).

A table the rules cannot limit to one project is refused rather than read whole. The database account
should still be SELECT-only and the session read-only (utils/db_engine.py): those hold even if this
module has a bug.
"""
import json
import logging
from typing import Iterable, List

import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)

MAX_ROWS = 50
HARD_MAX_ROWS = 200   # a LIMIT the model wrote itself is cut to this; the answer reads far fewer rows anyway
GUARD_CHECKS = ("parse_error", "multiple_statements", "not_select", "forbidden_operation", "unknown_table",
                "forbidden_function", "no_project_filter", "wrong_project")
_FORBIDDEN_FUNCTIONS = {"sleep", "benchmark", "load_file", "get_lock", "release_lock", "sys_exec", "sys_eval",
                        "is_free_lock", "is_used_lock", "release_all_locks", "master_pos_wait", "source_pos_wait",
                        "user", "session_user", "system_user", "current_user", "current_role", "database",
                        "schema", "version", "connection_id", "last_insert_id", "found_rows", "row_count",
                        "updatexml", "extractvalue", "name_const", "uuid_short", "uuid", "load_data"}
# The same, as the parser's own node types (VERSION() is CurrentVersion, DATABASE() is CurrentSchema).
_FORBIDDEN_FUNCTION_NODES = {"CurrentVersion", "CurrentUser", "CurrentSchema", "CurrentDatabase", "CurrentCatalog",
                             "SessionUser", "CurrentRole"}
# Functions the parser has no type for run only when they are named here: plain date, text and number
# helpers. An unknown name is refused, so a function added to MySQL later is closed until someone lists it.
_PLAIN_FUNCTIONS = set("""now curdate curtime sysdate utc_timestamp utc_date utc_time localtime localtimestamp date
time year month day hour minute second quarter week weekday weekofyear yearweek dayname monthname dayofweek
dayofmonth dayofyear last_day makedate timestampdiff timestampadd period_diff period_add datediff timediff
adddate subdate addtime subtime convert_tz str_to_date date_format time_format unix_timestamp from_unixtime
to_days from_days format field elt instr locate position ltrim rtrim trim reverse
replace left right mid substr substring substring_index concat concat_ws lcase ucase lower upper length
char_length character_length strcmp ifnull isnull nullif coalesce if least greatest abs ceil ceiling floor
round truncate sign mod pow power sqrt rand any_value rank dense_rank row_number ntile lag lead first_value
last_value percent_rank cume_dist json_extract json_unquote find_in_set group_concat""".split())
# Functions the parser does have a type for are allowed the same way, by list: these calls are parsed once at
# import and every function type found in them may be used. REPEAT, SPACE, LPAD and RPAD are left out on
# purpose (one call can build a 64 MB value inside the row limit), so are REGEXP and UUID.
_FUNCTION_SAMPLES = """COUNT(*); COUNT(DISTINCT a); SUM(a); AVG(a); MIN(a); MAX(a); COALESCE(a, 0); IFNULL(a, 0);
NULLIF(a, 0); IF(a, 1, 0); CASE WHEN a THEN 1 ELSE 0 END; CASE a WHEN 1 THEN 2 END; CONCAT(a, b); CONCAT_WS(' ', a, b);
LOWER(a); UPPER(a); LCASE(a); UCASE(a); TRIM(a); LTRIM(a); RTRIM(a); LENGTH(a); CHAR_LENGTH(a); SUBSTRING(a, 1, 2);
SUBSTR(a, 1, 2); MID(a, 1, 2); LEFT(a, 2); RIGHT(a, 2); REPLACE(a, 'x', 'y'); LOCATE('x', a); INSTR(a, 'x');
POSITION('x' IN a); SUBSTRING_INDEX(a, ',', 1); REVERSE(a); STRCMP(a, b); ROUND(a, 1); ROUND(a); FLOOR(a); CEIL(a);
CEILING(a); ABS(a); MOD(a, 2); a % 2; a DIV 2; POW(a, 2); POWER(a, 2); SQRT(a); SIGN(a); TRUNCATE(a, 1);
GREATEST(a, b); LEAST(a, b); NOW(); CURDATE(); CURTIME(); CURRENT_DATE; CURRENT_DATE(); CURRENT_TIMESTAMP;
CURRENT_TIMESTAMP(); CURRENT_TIME; LOCALTIME; LOCALTIMESTAMP; UTC_TIMESTAMP(); UTC_DATE(); DATE(a); TIME(a);
YEAR(a); MONTH(a); DAY(a); HOUR(a); MINUTE(a); SECOND(a); QUARTER(a); WEEK(a); WEEK(a, 1); WEEKDAY(a);
DAYOFWEEK(a); DAYOFMONTH(a); DAYOFYEAR(a); WEEKOFYEAR(a); YEARWEEK(a); YEARWEEK(a, 1); DAYNAME(a); MONTHNAME(a);
LAST_DAY(a); DATEDIFF(a, b); TIMEDIFF(a, b); TIMESTAMPDIFF(DAY, a, b); TIMESTAMPADD(DAY, 1, a);
DATE_ADD(a, INTERVAL 1 DAY); DATE_SUB(a, INTERVAL 1 DAY); ADDDATE(a, 1); SUBDATE(a, 1);
ADDDATE(a, INTERVAL 1 DAY); SUBDATE(a, INTERVAL 1 DAY); a + INTERVAL 1 DAY; a - INTERVAL 1 DAY;
DATE_FORMAT(a, '%Y-%m'); TIME_FORMAT(a, '%H'); STR_TO_DATE(a, '%Y-%m-%d'); UNIX_TIMESTAMP(a); UNIX_TIMESTAMP();
FROM_UNIXTIME(a); TO_DAYS(a); MAKEDATE(2026, 1); TIMESTAMP(a); EXTRACT(YEAR FROM a); CAST(a AS SIGNED);
CAST(a AS CHAR); CAST(a AS DATE); CAST(a AS DECIMAL(10, 2)); CONVERT(a, CHAR); CONVERT(a, SIGNED);
FIND_IN_SET(a, b); FIELD(a, 1, 2); FORMAT(a, 2); GROUP_CONCAT(a SEPARATOR ', ');
GROUP_CONCAT(DISTINCT a ORDER BY a SEPARATOR ', '); GROUP_CONCAT(a); EXISTS (SELECT 1); a AND b; a OR b; a XOR b;
NOT a; ISNULL(a); ANY_VALUE(a); ROW_NUMBER() OVER (ORDER BY a); RANK() OVER (ORDER BY a);
DENSE_RANK() OVER (ORDER BY a); NTILE(4) OVER (ORDER BY a); LAG(a) OVER (ORDER BY a); LEAD(a) OVER (ORDER BY a);
FIRST_VALUE(a) OVER (ORDER BY a); LAST_VALUE(a) OVER (ORDER BY a); PERCENT_RANK() OVER (ORDER BY a);
CUME_DIST() OVER (ORDER BY a); SUM(a) OVER (PARTITION BY b ORDER BY a); JSON_EXTRACT(a, '$.x');
JSON_UNQUOTE(JSON_EXTRACT(a, '$.x')); a -> '$.x'; a ->> '$.x'"""


def _function_nodes() -> frozenset:
    found = set()
    for sample in _FUNCTION_SAMPLES.split(";"):
        try:
            tree = sqlglot.parse_one(f"SELECT {sample.strip()} FROM t", read="mysql")
            found.update(type(f).__name__ for f in tree.find_all(exp.Func))
        except Exception as e:  # a sample this sqlglot cannot read only narrows the list
            logger.warning("Function sample %r not parsed, its function stays closed: %s", sample.strip(), e)
    return frozenset(found - {"Anonymous"})


_ALLOWED_FUNCTION_NODES = _function_nodes()
MAX_TABLE_READS = 12   # tables and CTEs one query may read; saved model queries use up to 10, mostly 1 to 4

# Node types that write, lock or leave the database; looked up by name so a sqlglot rename does not crash.
_FORBIDDEN_NODES = tuple(getattr(exp, n) for n in ("Insert", "Update", "Delete", "Drop", "Create", "Alter",
                                                     "Command", "Into", "Merge", "TruncateTable", "Lock",
                                                     "Grant", "Set", "Use") if hasattr(exp, n))
_QUERY_NODES = tuple(getattr(exp, n) for n in ("Select", "SetOperation", "Union", "Subquery") if hasattr(exp, n))
_VARIABLE_NODES = tuple(getattr(exp, n) for n in ("SessionParameter", "Parameter") if hasattr(exp, n))

# How model-written SQL may read each table: the WHERE clause of the view that replaces it.
#   project   rows of this project (the table has a project_id column)
#   self      the project's own row (planz_projects)
#   members   people on a task of this project, as assignee or collaborator (planz_users)
#   roles     role assignments of this project, or of its members when the table has no project_id
#   role_names  roles some member of this project holds (planz_roles)
#   settings  display settings only; the table also holds mail and integration settings
# A table that is not listed is read by rule "project" when it has a project_id column (scope_rules) and is
# refused otherwise.
SCOPE = {"planz_projects": "self", "planz_tasks": "project", "planz_milestones": "project",
         "planz_expenses": "project", "planz_budgets": "project", "planz_currency": "project",
         "planz_users": "members", "planz_roles_in_project": "roles", "planz_roles": "role_names",
         "planz_settings": "settings"}
SAFE_SETTINGS = ("currency_symbol", "currency_position", "default_currency", "date_format", "time_format",
                 "timezone", "first_day_of_week", "decimal_separator", "no_of_decimals")


# Columns of planz_users a query may read: the table also holds password hashes, e-mail, phone, address.
SAFE_USER_COLUMNS = ("id", "first_name", "last_name", "job_title", "user_type", "status", "deleted")
_SECRET_WORDS = ("password", "passwd", "secret", "token", "api_key", "apikey", "salt", "hash", "ssn", "otp")


def visible_columns(table: str, columns: dict | None) -> list | None:
    """Columns the view of a table shows; None = all of them. columns is {table: set of names} (table_columns).
    People: a fixed short list (the three name columns when the real columns are unknown). Any other table:
    everything except columns whose name says they hold a secret."""
    names = sorted(str(n).lower() for n in ((columns or {}).get(table) or ()))
    if table == "planz_users":
        return [c for c in SAFE_USER_COLUMNS if c in names] if names else ["id", "first_name", "last_name"]
    hidden = {c for c in names if any(word in c for word in _SECRET_WORDS)}
    return [c for c in names if c not in hidden] if hidden else None


def scope_rules(columns: dict | None) -> dict:
    """SCOPE fitted to the real tables. columns is {table: set of column names}, read from the database once
    (table_columns); None or a missing table keeps the rule of SCOPE.
    A table outside SCOPE gets rule "project" when it has a project_id column; planz_roles_in_project is
    limited by project_id when it has one ("roles_by_project") and by this project's people otherwise."""
    rules = dict(SCOPE)
    for table, names in (columns or {}).items():
        names = {str(n).lower() for n in names or ()}
        if table == "planz_roles_in_project" and "project_id" in names:
            rules[table] = "roles_by_project"
        elif table not in rules and "project_id" in names:
            rules[table] = "project"
    return rules


_columns_cache: dict = {}


def table_columns(db, tables: Iterable[str]) -> dict:
    """{table: set of column names} for the tables that exist, read once per database engine.
    Empty for a table that cannot be read (the rules of SCOPE then apply as they are); the reason is logged."""
    engine = getattr(db, "_engine", None)
    key = (id(engine), tuple(sorted(tables)))
    if key in _columns_cache:
        return _columns_cache[key]
    found = {}
    try:
        from sqlalchemy import inspect
        inspector = inspect(engine)
        existing = set(inspector.get_table_names())
        for table in key[1]:
            if table in existing:
                found[table] = {c["name"].lower() for c in inspector.get_columns(table)}
    except Exception as e:
        logger.warning("Columns of the PlanZ tables not read, default scope rules used: %s: %s",
                       type(e).__name__, e)
    _columns_cache[key] = found
    return found


def role_scope(db, alias: str = "rp", param: str = "project_id") -> str:
    """' AND rp.project_id = :project_id' when planz_roles_in_project has a project_id column, else ''.
    For the queries code writes itself: a person's role in another project must not show in this one."""
    names = table_columns(db, ["planz_roles_in_project"]).get("planz_roles_in_project") or set()
    return f" AND {alias}.project_id = :{param}" if "project_id" in names else ""


def _members_sql(project_id: int, column: str) -> str:
    return (f"EXISTS (SELECT 1 FROM planz_tasks AS scope_t WHERE scope_t.project_id = {project_id} AND "
            f"(scope_t.assigned_to = {column} OR FIND_IN_SET({column}, scope_t.collaborators) > 0))")


def _scope_condition(table: str, rule: str, project_id: int, members: list | None) -> str:
    """The WHERE clause of the view that stands in for the table. project_id is an int checked by the caller
    and members are ints from the database, so nothing here comes from the model or the user."""
    def people(column: str) -> str:
        if members is not None:
            ids = sorted({int(m) for m in members})
            return f"{column} IN ({', '.join(str(i) for i in ids)})" if ids else "1 = 0"
        return _members_sql(project_id, f"{table}.{column}")
    if rule == "project" or rule == "roles_by_project":
        return f"project_id = {project_id}"
    if rule == "self":
        return f"id = {project_id}"
    if rule == "members":
        return people("id")
    if rule == "roles":
        return people("user_id")
    if rule == "role_names":
        inner = (f"scope_rp.project_id = {project_id}" if members == "by_project" else
                 _scope_condition("scope_rp", "roles", project_id, members))
        return f"id IN (SELECT scope_rp.role_id FROM planz_roles_in_project AS scope_rp WHERE {inner})"
    if rule == "settings":
        return "setting_name IN ({})".format(", ".join(f"'{n}'" for n in SAFE_SETTINGS))
    raise ValueError(f"no scope rule {rule!r} for table {table}")


def view_sql(table: str, *, project_id: int, rules: dict | None = None, members: list | None = None,
             columns: dict | None = None) -> str:
    """'SELECT <visible columns> FROM table WHERE <this project>': what a query, or anything else shown to the
    model such as sample rows, may see of a table. Raises KeyError for a table with no rule."""
    rules = rules if rules is not None else SCOPE
    project_id = parse_project_id(project_id)
    rule = rules[table]
    who = "by_project" if rule == "role_names" and rules.get("planz_roles_in_project") == "roles_by_project" \
        else members
    shown = visible_columns(table, columns)
    if shown is not None and not shown:
        raise ValueError(f"no column of {table} may be read")
    what = "*" if shown is None else ", ".join(f"`{c}`" for c in shown)
    return f"SELECT {what} FROM {table} WHERE {_scope_condition(table, rule, project_id, who)}"


def _apply_scope(tree, project_id: int, rules: dict, members: list | None, cte_names: set,
                 columns: dict | None = None):
    """Replace every real table of the tree by its view. Returns the new tree (the input is not changed)."""
    tree = tree.copy()
    for table in list(tree.find_all(exp.Table)):
        if not table.db and not table.catalog and table.name in cte_names:
            continue
        view = sqlglot.parse_one(view_sql(table.name, project_id=project_id, rules=rules, members=members,
                                          columns=columns), read="mysql")
        table.replace(exp.Subquery(this=view, alias=exp.TableAlias(this=exp.to_identifier(table.alias_or_name))))
    for select in tree.find_all(exp.Select):
        select.set("hint", None)   # optimizer hints are the model's, not ours: none of them is needed
    return tree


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


def _cte_problems(tree, table_names: set) -> List[dict]:
    """A name defined by WITH is read as that CTE everywhere in the query, so the rules make that true:
    WITH only at the start of the query (a nested one is visible in its own subquery only, and the same
    name outside it would be the real table), no RECURSIVE, no CTE named like a table, and no CTE read
    before it is defined (MySQL then reads the real table of that name)."""
    problems = []
    root = None
    for node in tree.find_all(exp.With):
        if node.parent is not tree:
            problems.append(_problem("forbidden_operation", "WITH is allowed only at the start of the query, "
                                                            "not inside a subquery; move it to the top"))
        else:
            root = node
        if node.args.get("recursive"):
            problems.append(_problem("forbidden_operation", "WITH RECURSIVE is not allowed"))
    ctes = list(root.expressions) if root is not None else []
    names = [c.alias_or_name.lower() for c in ctes]
    for i, cte in enumerate(ctes):
        name = names[i]
        if name in table_names or name.startswith(("planz_", "scope_")) or names.count(name) > 1:
            problems.append(_problem("unknown_table", f"the WITH name '{cte.alias_or_name}' is a table name, starts "
                                                      "like one or is used twice; give it another name"))
        not_yet = set(names[i:])
        for table in cte.this.find_all(exp.Table):
            if not table.db and not table.catalog and table.name.lower() in not_yet:
                problems.append(_problem("unknown_table", f"'{table.name}' is read inside the WITH part before it "
                                                          "is defined; define it first"))
    return problems


def check_sql(sql: str, *, project_id: int, allowed_tables: Iterable[str], max_rows: int = MAX_ROWS,
              rules: dict | None = None, members: list | None = None, columns: dict | None = None) -> dict:
    """Returns {ok, sql, run_sql, scoped_sql, problems, added_limit}.

    sql is the model's text without a trailing semicolon, plus 'LIMIT max_rows' when the outer query has
    none: what the answer and the trace show. run_sql is what goes to the database: the same query with
    every table read through its view of this project (see the module text), no comments, and the row limit.
    scoped_sql is run_sql without a limit this function added, for counting every matching row.
    rules: scope_rules() of the real tables; None uses SCOPE. members: ids of the people on this project's
    tasks when the caller has them (a short IN list); None lets the database find them. columns:
    table_columns() of the real tables, for the columns each view shows (visible_columns)."""
    text = (sql or "").strip().rstrip(";").rstrip()
    result = {"ok": False, "sql": text, "run_sql": None, "scoped_sql": None, "problems": [], "added_limit": False}
    project_id = parse_project_id(project_id)   # it is written into the views: never anything but an int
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
        unknown = isinstance(func, exp.Anonymous)
        name = (func.name if unknown else func.sql_name()).lower()
        if name in _FORBIDDEN_FUNCTIONS or type(func).__name__ in _FORBIDDEN_FUNCTION_NODES:
            problems.append(_problem("forbidden_function", f"function {name.upper()} is not allowed"))
        elif (unknown and name not in _PLAIN_FUNCTIONS) or \
                (not unknown and type(func).__name__ not in _ALLOWED_FUNCTION_NODES):
            problems.append(_problem("forbidden_function", f"function {name.upper()} is not on the list of "
                                                           "functions a query may call; write it another way"))
        if isinstance(func.parent, exp.Dot):
            # mysql.concat(1): a function of another schema, judged by its bare name above
            problems.append(_problem("forbidden_function", f"function {name.upper()} is called with a schema "
                                                           "name in front; call it without one"))
    if any(True for _ in tree.find_all(*_VARIABLE_NODES)):
        problems.append(_problem("forbidden_function", "system and user variables (@@name, @name) are not "
                                                       "allowed in a query"))

    if any(True for _ in tree.find_all(exp.Fetch)):
        problems.append(_problem("forbidden_operation", "FETCH FIRST is not MySQL; use LIMIT"))
    odd = tuple(getattr(exp, n) for n in ("Aliases", "Default") if hasattr(exp, n))
    if odd and any(True for _ in tree.find_all(*odd)):
        # DEFAULT(column): read by the parser as a column with a list of aliases and written back as text
        # MySQL cannot run. What cannot be written back the way it was read does not run.
        problems.append(_problem("forbidden_function", "DEFAULT(column) and alias lists are not allowed"))

    rules = rules if rules is not None else SCOPE
    allowed = set(allowed_tables)
    problems.extend(_cte_problems(tree, {t.lower() for t in allowed | set(rules) | set(SCOPE) | set(columns or ())}))
    cte_names = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
    real_tables = set()
    reads = sum(1 for _ in tree.find_all(exp.Table))
    if reads > MAX_TABLE_READS:
        problems.append(_problem("forbidden_operation", f"the query reads {reads} tables, more than "
                                                        f"{MAX_TABLE_READS}; write it with fewer joins"))
    for table in tree.find_all(exp.Table):
        qualified = ".".join(p for p in (table.catalog, table.db, table.name) if p)
        if not table.db and not table.catalog and table.name in cte_names:
            continue
        if table.db or table.catalog or table.name not in allowed:
            problems.append(_problem("unknown_table", f"table '{qualified}' is not allowed; use only: "
                                                      f"{', '.join(sorted(allowed & set(rules)))}"))
        elif table.name not in rules:
            # Fail closed: a table nobody said how to limit to one project is not read at all.
            problems.append(_problem("unknown_table", f"table '{qualified}' cannot be limited to one project, "
                                                      f"so it is not available; use only: "
                                                      f"{', '.join(sorted(allowed & set(rules)))}"))
        else:
            real_tables.add(table.name)

    problems.extend(_scope_problems(tree, project_id, real_tables))
    if problems:
        return result
    try:
        # identify=True: every name is written in backticks, so a bare word MySQL or MariaDB would evaluate
        # (CURRENT_ROLE) is only ever a column name.
        scoped = _apply_scope(tree, project_id, rules, members, cte_names, columns)
        limit = scoped.args.get("limit")
        # A LIMIT inside the query (a UNION branch, a derived table) is capped like the outer one: left as
        # written, "LIMIT 100000000" over a join lets the server build that many rows before the outer cut.
        for inner in scoped.find_all(exp.Limit):
            size = _literal(inner.expression)
            if inner is not limit and (size is None or not size.strip().isdigit() or int(size) > HARD_MAX_ROWS):
                inner.set("expression", exp.Literal.number(HARD_MAX_ROWS))
        result["scoped_sql"] = scoped.sql(dialect="mysql", comments=False, identify=True)
        if limit is None:
            # New line: a trailing '-- comment' must not swallow the LIMIT.
            result["sql"] = f"{text}\nLIMIT {max_rows}"
            result["added_limit"] = True
            result["run_sql"] = f"{result['scoped_sql']}\nLIMIT {max_rows}"
        else:
            wanted = _literal(limit.expression)
            if wanted is None or not wanted.strip().isdigit() or int(wanted) > HARD_MAX_ROWS:
                # "LIMIT 100000000" or a computed limit: the outer limit is ours to cap.
                limit.set("expression", exp.Literal.number(HARD_MAX_ROWS))
                logger.info("Outer LIMIT %s cut to %s", wanted, HARD_MAX_ROWS)
            result["run_sql"] = scoped.sql(dialect="mysql", comments=False, identify=True)
        # Checked on the text that will run, whatever form the limit was written in.
        outer = sqlglot.parse_one(result["run_sql"], read="mysql").args.get("limit")
        size = _literal(outer.expression) if isinstance(outer, exp.Limit) else None
        if size is None or not size.strip().isdigit() or int(size) > max(HARD_MAX_ROWS, max_rows):
            raise ValueError("the row limit is not in place")
    except Exception as e:
        # Nothing runs unscoped: a query the rewrite cannot handle is refused, with the reason.
        logger.error("Scope rewrite failed, query refused: %s: %s", type(e).__name__, e)
        problems.append(_problem("parse_error", "the query could not be limited to this project "
                                                f"({type(e).__name__}); write it in a simpler form"))
        result["run_sql"] = result["scoped_sql"] = None
        return result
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
