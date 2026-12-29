"""A subset of ServiceNow encoded queries (`sysparm_query`).

Terms join with `^` (AND). Supported operators: `=`, `!=`, `IN`, `NOT IN`,
`>`, `>=`, `<`, `<=`, `STARTSWITH`, `ISEMPTY`, `ISNOTEMPTY`, and the
`ORDERBY<field>` / `ORDERBYDESC<field>` terms. A term the mock does not know
fails the request with 400, so a client never gets every row back for a typo
(a real instance can, per `glide.invalid_query.returns_no_rows`).
"""

import re
from collections.abc import Callable

from pydantic import BaseModel

Row = dict[str, str]


class QueryError(ValueError):
    pass


class _Condition(BaseModel):
    field: str
    operator: str
    value: str


class ParsedQuery(BaseModel):
    conditions: list[_Condition]
    order_by: list[tuple[str, bool]]  # (field, descending)


_FIELD = r"[a-zA-Z_][a-zA-Z0-9_.]*"
# Longest operators first, so `>=` does not parse as `>`.
_OPERATOR_PATTERN = re.compile(
    rf"^({_FIELD})(NOT IN|ISNOTEMPTY|ISEMPTY|STARTSWITH|IN|!=|>=|<=|=|>|<)(.*)$"
)


def parse_query(query: str | None) -> ParsedQuery:
    conditions: list[_Condition] = []
    order_by: list[tuple[str, bool]] = []
    for term in (query or "").split("^"):
        term = term.strip()
        if not term:
            continue
        if term.startswith("ORDERBYDESC"):
            order_by.append((term[len("ORDERBYDESC") :], True))
            continue
        if term.startswith("ORDERBY"):
            order_by.append((term[len("ORDERBY") :], False))
            continue
        # An `^OR` or `^NQ` term parses as an unknown field and fails later.
        match = _OPERATOR_PATTERN.match(term)
        if match is None:
            raise QueryError(f"The mock cannot parse the term {term!r}")
        field, operator, value = match.groups()
        if operator in ("ISEMPTY", "ISNOTEMPTY") and value:
            raise QueryError(f"{operator} takes no value: {term!r}")
        conditions.append(_Condition(field=field, operator=operator, value=value))
    return ParsedQuery(conditions=conditions, order_by=order_by)


def _compare(left: str, right: str, operator: str) -> bool:
    # Dates ("YYYY-MM-DD HH:MM:SS") and sys_ids compare as strings.
    comparisons: dict[str, Callable[[str, str], bool]] = {
        ">": lambda a, b: a > b,
        ">=": lambda a, b: a >= b,
        "<": lambda a, b: a < b,
        "<=": lambda a, b: a <= b,
    }
    return comparisons[operator](left, right)


def _matches(row: Row, condition: _Condition) -> bool:
    if condition.field not in row:
        raise QueryError(f"Unknown field {condition.field!r}")
    value = row[condition.field]
    operator = condition.operator
    if operator == "=":
        return value == condition.value
    if operator == "!=":
        return value != condition.value
    if operator == "IN":
        return value in condition.value.split(",")
    if operator == "NOT IN":
        return value not in condition.value.split(",")
    if operator == "STARTSWITH":
        return value.startswith(condition.value)
    if operator == "ISEMPTY":
        return value == ""
    if operator == "ISNOTEMPTY":
        return value != ""
    return _compare(value, condition.value, operator)


def filter_and_sort(rows: list[Row], query: ParsedQuery) -> list[Row]:
    selected = [row for row in rows if all(_matches(row, c) for c in query.conditions)]
    for field, descending in reversed(query.order_by):
        if selected and field not in selected[0]:
            raise QueryError(f"Unknown order field {field!r}")
        selected.sort(key=lambda row: row[field], reverse=descending)
    return selected


def sys_ids_in_query(query: ParsedQuery) -> list[str] | None:
    """The ids of a `sys_idIN` term, which the access check sends."""
    for condition in query.conditions:
        if condition.field == "sys_id" and condition.operator == "IN":
            return condition.value.split(",")
    return None
