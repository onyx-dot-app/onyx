#!/usr/bin/env python3
"""Fail when runtime code names a tenant table or sequence as text in SQL.

On a multi-tenant deployment each tenant's tables live in that tenant's
Postgres schema. Onyx does not set search_path. SQLAlchemy's
schema_translate_map adds the tenant schema only when it renders a Table or
Sequence object, so a table or sequence name written as text resolves against
public, where tenant tables do not exist. The check reads the source only and
flags three shapes:

- A table name read from a model, `Model.__tablename__` or
  `Model.__table__.name`, passed to a SQL function call (`func.*`) or built
  into raw SQL (`text`, `exec_driver_sql`, `execute`, `literal_column`,
  `DDL`). A name passed to another call, such as `Sequence(...)`, passes: the
  object it builds gets the tenant schema.
- An unqualified string literal passed to a function that resolves a relation
  name (`nextval`, `pg_get_serial_sequence`, `to_regclass`, ...), as a
  `func.*` call or inside raw SQL, and a `'name'::regclass` cast.
- Raw SQL that names a tenant table after FROM, JOIN, INTO, UPDATE, TABLE,
  TRUNCATE, REFERENCES or ON without a schema. The tenant tables are the
  `__tablename__` and `Table("name", ...)` definitions under the checked
  roots, less the tables that set a schema in `__table_args__`.

It follows a raw SQL argument through string concatenation, `%`, `.format()`
and a name assigned a string in the same scope or at module level. Table
references in SQL string literals and comments pass. Postgres folds an unquoted name to lower case, so the check
does too. It does not follow a table
name through a variable. A name qualified with a schema (`public.x`,
`{schema}.x`) passes.

Usage, from the repo root:
    python3 backend/lint/check_sql_table_names.py [<file> ...]
With no files it checks every default root. The table list always comes from
the default roots.
"""

import ast
import io
import re
import sys
import tokenize
from collections import ChainMap
from collections.abc import Iterable, Mapping
from pathlib import Path

# A deliberate exception opts out per statement and must say why:
#     # sql-table-name: allow (<reason>)
ALLOW_MARKER = "sql-table-name: allow"
_ALLOW_WITH_REASON = re.compile(re.escape(ALLOW_MARKER) + r"\s*\(\s*[^\s)][^)]*\)")
_BACKEND_DIR = Path(__file__).resolve().parents[1]
_DEFAULT_ROOTS = ("onyx", "ee", "shared_configs", "model_server", "scripts")

_RAW_SQL_CALLS = {"text", "exec_driver_sql", "execute", "literal_column", "DDL"}
_RELATION_FUNCTIONS = {
    "currval",
    "nextval",
    "pg_get_serial_sequence",
    "pg_indexes_size",
    "pg_relation_size",
    "pg_table_size",
    "pg_total_relation_size",
    "setval",
    "to_regclass",
}
# Stands for an interpolated value, so "FROM {schema}.x" reads as qualified.
_EXPR = "__expr__"
# Stands for an interpolated model table name.
_MODEL_TABLE = "__model_table__"
_IDENT = r'("?)([A-Za-z_][A-Za-z0-9_$]*)\1'
_TABLE_REFERENCE = re.compile(
    r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE|TRUNCATE|REFERENCES|ON)\s+"
    r"(?:ONLY\s+)?(?:IF\s+(?:NOT\s+)?EXISTS\s+)?" + _IDENT + r"(?![\w$]|\s*\.)",
    re.IGNORECASE,
)
_RELATION_LITERAL = re.compile(
    r"\b(" + "|".join(sorted(_RELATION_FUNCTIONS)) + r")\s*\(\s*'([^'.]+)'",
    re.IGNORECASE,
)
_REGCLASS_CAST = re.compile(r"'([^'.]+)'\s*::\s*regclass", re.IGNORECASE)
# String literals, quoted identifiers and comments, in one pass so that each
# hides the markers of the others.
_SQL_NON_CODE = re.compile(
    r"(?P<literal>'(?:[^']|'')*')"
    r'|(?P<identifier>"(?:[^"]|"")*")'
    r"|(?P<comment>--[^\n]*|/\*.*?\*/)",
    re.DOTALL,
)
_PLAIN_IDENTIFIER = re.compile(r'"[A-Za-z_][A-Za-z0-9_$]*"')
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)

_FIX = (
    "Use the ORM objects so schema_translate_map adds the tenant schema: "
    "select(Model) / update(Model) / Model.__table__ for tables, "
    "Sequence(...).next_value() or the column's own default for sequences."
)
_FIX_MODEL_NAME = "{expr} turns a table into text for SQL. " + _FIX
_FIX_RELATION = "{function}('{name}') names a relation as text. " + _FIX
_FIX_REGCLASS = "'{name}'::regclass names a relation as text. " + _FIX
_FIX_TABLE = 'raw SQL names table "{name}" without a schema. ' + _FIX
_FIX_REASON = (
    f"`# {ALLOW_MARKER}` needs a reason. Write `# {ALLOW_MARKER} (<why the "
    "name must be text>)`."
)


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    if isinstance(node.func, ast.Name):
        return node.func.id
    return None


def _is_func_call(node: ast.Call) -> bool:
    """`func.x(...)` or `sa.func.x(...)`."""
    owner = node.func.value if isinstance(node.func, ast.Attribute) else None
    return (isinstance(owner, ast.Name) and owner.id == "func") or (
        isinstance(owner, ast.Attribute) and owner.attr == "func"
    )


def _is_model_table_name(node: ast.AST) -> bool:
    """`X.__tablename__`, `X.__table__.name` or `cast(Table, X.__table__).name`."""
    if not isinstance(node, ast.Attribute):
        return False
    if node.attr == "__tablename__":
        return True
    if node.attr != "name":
        return False
    table = node.value
    if isinstance(table, ast.Call) and _call_name(table) == "cast" and table.args:
        table = table.args[-1]
    return isinstance(table, ast.Attribute) and table.attr == "__table__"


def _string_assignments(scope: ast.AST) -> dict[str, list[ast.expr]]:
    """Values assigned to each name in one scope, not in the scopes it nests.
    A parameter has no known value, and hides an outer name."""
    assigned: dict[str, list[ast.expr]] = (
        {
            arg.arg: []
            for arg in (
                *scope.args.posonlyargs,
                *scope.args.args,
                *scope.args.kwonlyargs,
                scope.args.vararg,
                scope.args.kwarg,
            )
            if arg is not None
        }
        if isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda)
        else {}
    )
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        if isinstance(node, _SCOPES):
            continue
        pending.extend(ast.iter_child_nodes(node))
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                assigned.setdefault(target.id, []).append(value)
    return assigned


def _with_model_table(texts: list[str], values: list[ast.expr]) -> list[str]:
    """Mark the texts when a model table name fills a placeholder."""
    if any(map(_is_model_table_name, values)):
        return [text + _MODEL_TABLE for text in texts]
    return texts


def _sql_texts(
    node: ast.expr, assigned: Mapping[str, list[ast.expr]], seen: frozenset[str]
) -> list[str]:
    """Every text the expression can produce, interpolated values as _EXPR."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if _is_model_table_name(node):
        return [_MODEL_TABLE]
    if isinstance(node, ast.JoinedStr):
        return [
            "".join(
                part.value
                if isinstance(part, ast.Constant) and isinstance(part.value, str)
                else _MODEL_TABLE
                if isinstance(part, ast.FormattedValue)
                and _is_model_table_name(part.value)
                else _EXPR
                for part in node.values
            )
        ]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        lefts = _sql_texts(node.left, assigned, seen) or [_EXPR]
        rights = _sql_texts(node.right, assigned, seen) or [_EXPR]
        return [left + right for left in lefts for right in rights]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        values = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
        return _with_model_table(_sql_texts(node.left, assigned, seen), values)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    ):
        values = [*node.args, *(keyword.value for keyword in node.keywords)]
        return _with_model_table(_sql_texts(node.func.value, assigned, seen), values)
    if isinstance(node, ast.Name) and node.id not in seen:
        return [
            text
            for value in assigned.get(node.id, [])
            for text in _sql_texts(value, assigned, seen | {node.id})
        ]
    return []


def _identifier(match: re.Match[str]) -> str:
    """Postgres folds an unquoted name to lower case."""
    return match.group(2) if match.group(1) else match.group(2).lower()


def _raw_sql_problems(sql: str, tables: frozenset[str]) -> list[str]:
    problems = (
        [_FIX_MODEL_NAME.format(expr="a model table name")]
        if _MODEL_TABLE in sql
        else []
    )
    # Literals stay for the relation checks; comments go.
    without_comments = _SQL_NON_CODE.sub(
        lambda match: " " if match["comment"] else match[0], sql
    )
    # A quoted identifier stays only when it can name a table, so the words
    # in a quoted column name such as "FROM document" read as no keyword.
    code = _SQL_NON_CODE.sub(
        lambda match: (
            match[0]
            if match["identifier"] and _PLAIN_IDENTIFIER.fullmatch(match[0])
            else ' "_" '
            if match["identifier"]
            else " "
        ),
        sql,
    )
    problems += [
        _FIX_TABLE.format(name=name)
        for name in map(_identifier, _TABLE_REFERENCE.finditer(code))
        if name in tables
    ]
    problems += [
        _FIX_RELATION.format(function=match.group(1), name=match.group(2))
        for match in _RELATION_LITERAL.finditer(without_comments)
    ]
    problems += [
        _FIX_REGCLASS.format(name=match.group(1))
        for match in _REGCLASS_CAST.finditer(without_comments)
    ]
    return problems


class _Finder(ast.NodeVisitor):
    def __init__(
        self,
        comments: dict[int, str],
        tables: frozenset[str],
        module: ast.Module,
    ) -> None:
        self._comments = comments
        self._tables = tables
        # Each scope's names and whether it is a class body, outermost first.
        self._scopes = [(_string_assignments(module), False)]
        self._statement: ast.stmt | None = None
        # Whether the nearest enclosing call, past `.format()`, takes SQL.
        self._in_sql_call = [False]
        self._call_lines: list[int] = []
        self.found: dict[int, str] = {}

    def visit(self, node: ast.AST) -> None:
        outer = self._statement
        if isinstance(node, ast.stmt):
            self._statement = node
        if isinstance(node, _SCOPES):
            self._scopes.append(
                (_string_assignments(node), isinstance(node, ast.ClassDef))
            )
            super().visit(node)
            self._scopes.pop()
        elif isinstance(node, ast.Call) and _call_name(node) != "format":
            self._in_sql_call.append(
                _is_func_call(node) or _call_name(node) in _RAW_SQL_CALLS
            )
            self._call_lines.append(node.lineno)
            super().visit(node)
            self._call_lines.pop()
            self._in_sql_call.pop()
        else:
            super().visit(node)
        self._statement = outer

    def _visible_names(self) -> ChainMap[str, list[ast.expr]]:
        """Innermost scope first. Like Python, an inner scope does not see the
        names of a class body around it."""
        *outer, (innermost, _) = self._scopes
        return ChainMap(
            innermost,
            *(names for names, is_class in reversed(outer) if not is_class),
        )

    def _flag(self, node: ast.expr, message: str) -> None:
        """The marker exempts one node: on its own lines, the first line of a
        call around it, or its statement's first line."""
        end = node.end_lineno or node.lineno
        lines = {*range(node.lineno, end + 1), *self._call_lines}
        if self._statement is not None:
            lines.add(self._statement.lineno)
        marked = [self._comments[line] for line in lines if line in self._comments]
        if any(_ALLOW_WITH_REASON.search(line) for line in marked):
            return
        if any(ALLOW_MARKER in line for line in marked):
            message = _FIX_REASON
        self.found.setdefault(node.lineno, message)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if self._in_sql_call[-1] and _is_model_table_name(node):
            self._flag(node, _FIX_MODEL_NAME.format(expr=ast.unparse(node)))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node)
        if _is_func_call(node) and name in _RELATION_FUNCTIONS and node.args:
            relation = node.args[0]
            if (
                isinstance(relation, ast.Constant)
                and isinstance(relation.value, str)
                and "." not in relation.value
            ):
                self._flag(
                    node, _FIX_RELATION.format(function=name, name=relation.value)
                )
        if name in _RAW_SQL_CALLS and node.args:
            for sql in _sql_texts(node.args[0], self._visible_names(), frozenset()):
                for problem in _raw_sql_problems(sql, self._tables):
                    self._flag(node, problem)
        self.generic_visit(node)


def find_text_table_names(source: str, tables: Iterable[str]) -> dict[int, str]:
    """One-based line number of each table or sequence named as text, with its fix."""
    # Comments only, so marker text in a string does not exempt a call.
    comments = {
        token.start[0]: token.string
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
    }
    tree = ast.parse(source)
    finder = _Finder(comments, frozenset(tables), tree)
    finder.visit(tree)
    return dict(sorted(finder.found.items()))


def _sets_schema(table_args: ast.expr) -> bool:
    candidates = table_args.elts if isinstance(table_args, ast.Tuple) else [table_args]
    return any(
        isinstance(arg, ast.Dict)
        and any(
            isinstance(key, ast.Constant) and key.value == "schema" for key in arg.keys
        )
        for arg in candidates
    )


def tenant_table_names(source: str) -> set[str]:
    """Tables a module defines without a schema of their own."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ClassDef):
            body = _string_assignments(node)
            name = next(iter(body.get("__tablename__", [])), None)
            table_args = body.get("__table_args__", [])
            if (
                isinstance(name, ast.Constant)
                and isinstance(name.value, str)
                and not any(map(_sets_schema, table_args))
            ):
                names.add(name.value)
        elif (
            isinstance(node, ast.Call)
            and _call_name(node) == "Table"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and not any(keyword.arg == "schema" for keyword in node.keywords)
        ):
            names.add(node.args[0].value)
    return names


def _default_files() -> list[Path]:
    return sorted(
        path for root in _DEFAULT_ROOTS for path in (_BACKEND_DIR / root).rglob("*.py")
    )


def main(paths: list[str]) -> int:
    defaults = _default_files()
    sources = {path: path.read_text() for path in defaults}
    tables = {
        name
        for source in sources.values()
        if "__tablename__" in source or "Table(" in source
        for name in tenant_table_names(source)
    }
    files = [Path(path) for path in paths] if paths else defaults
    failures: list[str] = []
    for path in files:
        if path.suffix != ".py" or not path.is_file():
            continue
        source = sources.get(path.resolve()) or path.read_text()
        found = find_text_table_names(source, tables)
        failures.extend(f"{path}:{line}: {fix}" for line, fix in found.items())
    if not failures:
        return 0
    print("SQL must name tenant tables and sequences through ORM objects:")
    print("\n".join(f"  {failure}" for failure in failures))
    print(
        f"A deliberate exception may carry `# {ALLOW_MARKER} (<reason>)` on the "
        "line that opens the call."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
