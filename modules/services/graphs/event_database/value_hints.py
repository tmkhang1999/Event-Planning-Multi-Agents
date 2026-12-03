"""When a query runs but returns 0 rows, check whether a name in it exists at all.

'Show the tasks of Lan' often fails because the user is stored as 'Lan Anh', or a budget category is
misspelled. Code finds the text values the query filters on (first_name, last_name, title), looks up
what this project really has in those columns, and offers the closest ones to the model for one more
try. Values from other projects are never looked up.
"""
import difflib
import logging
from typing import Callable, List

import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)

TEXT_COLUMNS = ("first_name", "last_name", "title")
MIN_RATIO = 0.6


def _owner(column, aliases: dict, cte_names: set) -> str | None:
    if column.table:
        return aliases.get(column.table)
    select = column.find_ancestor(exp.Select)
    if select is None:
        return None
    # Tables of this SELECT only, not of nested ones.
    names = {t.name for t in select.find_all(exp.Table)
             if t.find_ancestor(exp.Select) is select and t.name not in cte_names}
    return names.pop() if len(names) == 1 else None


def named_values(sql: str) -> List[dict]:
    """Text values the query compares with = or LIKE on a name column, with the table that owns it."""
    try:
        tree = sqlglot.parse_one(sql, read="mysql")
    except Exception:
        return []
    cte_names = {c.alias_or_name for c in tree.find_all(exp.CTE)}
    aliases = {t.alias_or_name: t.name for t in tree.find_all(exp.Table) if t.name not in cte_names}
    found, seen = [], set()
    for pred in tree.find_all(exp.EQ, exp.Like, exp.ILike):
        for col, lit in ((pred.this, pred.expression), (pred.expression, pred.this)):
            if not (isinstance(col, exp.Column) and col.name in TEXT_COLUMNS and isinstance(lit, exp.Literal)
                    and lit.is_string):
                continue
            value = str(lit.this).strip("%").strip()
            table = _owner(col, aliases, cte_names)
            if value and table and (table, col.name, value) not in seen:
                seen.add((table, col.name, value))
                found.append({"table": table, "column": col.name, "value": value})
    return found


def _closest(value: str, options: List[str], limit: int = 3) -> List[str]:
    v = value.lower()
    scored = []
    for option in options:
        o = option.lower()
        contains = (v in o) or (len(o) >= 3 and o in v)
        ratio = difflib.SequenceMatcher(None, v, o).ratio()
        if contains or ratio >= MIN_RATIO:
            scored.append((not contains, -ratio, option))
    return [option for _, _, option in sorted(scored)[:limit]]


def suggest(named: List[dict], fetch: Callable[[str, str], List[str]]) -> List[dict]:
    """For each value missing from its column, the closest values that exist. fetch(table, column) returns
    the project's distinct values; if it fails, that column is skipped and the reason logged."""
    cache, out = {}, []
    for item in named:
        key = (item["table"], item["column"])
        if key not in cache:
            try:
                cache[key] = [str(v) for v in fetch(*key) if v is not None]
            except Exception as e:
                logger.error("Value lookup for %s.%s failed: %s", *key, e)
                cache[key] = []
        options = cache[key]
        if not options or item["value"].lower() in {o.lower() for o in options}:
            continue  # the value exists (0 rows come from another filter) or nothing to compare
        closest = _closest(item["value"], options)
        if closest:
            out.append({**item, "closest": closest})
    return out
