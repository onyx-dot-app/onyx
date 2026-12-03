"""The migration determinism check flags run-dependent values anywhere in a
new revision but its downgrade, leaves schema defaults, updates, history and
allow-marked statements alone, and walks the chain to find history."""

from pathlib import Path

import pytest
from scripts import check_migration_determinism

_MARKER = "mmm"


def _in_upgrade(line: str) -> str:
    return f"def upgrade() -> None:\n    {line}\n"


@pytest.mark.parametrize(
    "line",
    [
        'op.execute("INSERT INTO tool (id, created_at) VALUES (1, now())")',
        'op.execute("INSERT INTO tool (id) VALUES (gen_random_uuid())")',
        'op.execute("INSERT INTO tool (id, at) VALUES (1, current_timestamp)")',
        "op.execute(insert(tool_table).values(id=uuid4(), name='x'))",
        "op.execute(insert(tool_table).values(id=1, created_at=func.now()))",
        "op.execute(tool_table.insert().values(id=1, created_at=sa.func.now()))",
        "op.bulk_insert(tool_table, [{'id': str(uuid.uuid4())}])",
        "new_id = uuid4()",
        "stamp = func.now()",
        "row.update({'created_at': sa.func.now()})",
        "op.bulk_insert(tool_table, [{'id': 1, 'created_at': sa.func.now()}])",
        "stamp = datetime.now()",
        "stamp = datetime.datetime.utcnow()",
        "seed = random.randint(1, 10)",
        'api_key = os.environ["EXA_API_KEY"]',
        'api_key = os.getenv("EXA_API_KEY")',
        'api_key = os.environ.get("EXA_API_KEY")',
    ],
)
def test_run_dependent_values_are_flagged(line: str) -> None:
    assert check_migration_determinism.find_run_dependent_values(_in_upgrade(line)) == [
        2
    ]


@pytest.mark.parametrize(
    "line",
    [
        'op.add_column("tool", sa.Column("c", sa.DateTime(), server_default=sa.text("now()")))',
        'op.add_column("tool", sa.Column("c", sa.DateTime(), server_default=func.now()))',
        'op.create_table("t", sa.Column("c", sa.DateTime(), server_default=sa.func.now()))',
        'op.alter_column("tool", "c", server_default=func.now())',
        "op.execute(sa.update(tool).values(updated_at=sa.func.now()))",
        "op.execute(tool_table.update().values(updated_at=sa.func.now()))",
        "op.execute(update(tool).where(tool.c.id == 1).values(updated_at=func.now()))",
        "op.execute(\"UPDATE tool SET updated_at = now() WHERE name = 'x'\")",
        "op.execute(\"INSERT INTO tool (id, name) VALUES (1, 'x')\")",
        "op.execute(insert(tool_table).values(id=1, name='x'))",
        "op.bulk_insert(tool_table, [{'id': 1, 'name': 'x'}])",
        '"""ids were generated with uuid4() at the time"""',
        "op.execute(insert(t).values(id=uuid4()))  # migration-determinism: allow",
    ],
)
def test_fixed_values_and_schema_defaults_pass(line: str) -> None:
    assert (
        check_migration_determinism.find_run_dependent_values(_in_upgrade(line)) == []
    )


@pytest.mark.parametrize(
    ("imports", "iterable"),
    [
        ("from onyx.configs.constants import DocumentSource", "DocumentSource"),
        ("from onyx.configs.constants import DocumentSource as Source", "Source"),
        ("import onyx.configs.constants", "onyx.configs.constants.DocumentSource"),
        ("import onyx.configs.constants as constants", "constants.DocumentSource"),
    ],
)
@pytest.mark.parametrize(
    "loop",
    [
        "for source in {iterable}:\n        op.execute(insert(t).values(source=source.value))",
        "op.bulk_insert(t, [{{'source': s.value}} for s in {iterable}])",
        "op.bulk_insert(t, [{{'source': s.value}} for s in list({iterable})])",
    ],
)
def test_loops_over_app_imports_are_flagged(
    imports: str, iterable: str, loop: str
) -> None:
    source = f"{imports}\n\n\n{_in_upgrade(loop.format(iterable=iterable))}"
    assert check_migration_determinism.find_run_dependent_values(source) == [5]


_IMPORT = "from onyx.configs.constants import DocumentSource\n\n\n"


@pytest.mark.parametrize(
    ("source", "line"),
    [
        (
            "from onyx.configs.constants import DocumentSource\n"
            "SOURCES: list[DocumentSource] = list(DocumentSource)\n\n\n"
            + _in_upgrade("for s in SOURCES:\n        pass"),
            6,
        ),
        (
            _IMPORT + "def upgrade() -> None:\n"
            "    members = list(DocumentSource)\n"
            "    for s in [*members]:\n"
            "        pass\n",
            6,
        ),
        # The alias of an alias comes first in the file.
        (
            _IMPORT + "def upgrade() -> None:\n"
            "    copied = sorted(members)\n"
            "    for s in copied:\n"
            "        pass\n\n\n"
            "members = list(DocumentSource)\n",
            6,
        ),
        (
            _IMPORT + "def upgrade() -> None:\n"
            "    if (members := list(DocumentSource)):\n"
            "        for s in members:\n"
            "            pass\n",
            6,
        ),
        (_IMPORT + _in_upgrade("for s in map(str, DocumentSource):\n        pass"), 5),
        (
            "import itertools\n"
            + _IMPORT
            + _in_upgrade("for s in itertools.chain(DocumentSource):\n        pass"),
            6,
        ),
        (
            "import itertools as it\n"
            + _IMPORT
            + _in_upgrade("for s in it.chain(DocumentSource):\n        pass"),
            6,
        ),
        (
            "from itertools import chain as flatten\n"
            + _IMPORT
            + _in_upgrade("for s in flatten(DocumentSource):\n        pass"),
            6,
        ),
        (
            "from onyx.tools import registry\n\n\n"
            + _in_upgrade("for name in {**registry.get_tools()}:\n        pass"),
            5,
        ),
        (
            "from onyx.tools import registry\n\n\n"
            + _in_upgrade("for name in dict(**registry.TOOLS):\n        pass"),
            5,
        ),
        (
            "from itertools import *\n"
            + _IMPORT
            + _in_upgrade("for key, group in groupby(DocumentSource):\n        pass"),
            6,
        ),
        (
            "from onyx.tools import registry\n\n\n"
            + _in_upgrade(
                "for name, tool in registry.get_tools().items():\n        pass"
            ),
            5,
        ),
    ],
)
def test_loops_over_derived_app_values_are_flagged(source: str, line: int) -> None:
    assert check_migration_determinism.find_run_dependent_values(source) == [line]


@pytest.mark.parametrize(
    "source",
    [
        'SOURCES = ("SLACK", "WEB")\n\n\n'
        + _in_upgrade(
            "for name in SOURCES:\n        op.execute(insert(t).values(source=name))"
        ),
        "from onyx.configs.constants import DocumentSource\n\n\n"
        + _in_upgrade("op.execute(insert(t).values(source=DocumentSource.SLACK.name))"),
        "from onyx.db.enums import Reason\n\n\n"
        + _in_upgrade(
            "for column in (sa.Column('c', sa.Enum(Reason)),):\n"
            "        op.add_column('t', column)"
        ),
        # Rows a query returns exist already; one member filters them.
        "from onyx.configs.constants import DocumentSource\n\n\n"
        "def upgrade() -> None:\n"
        "    table = sa.table('t', sa.column('source', sa.Enum(DocumentSource)))\n"
        "    for row in bind.execute(\n"
        "        sa.select(table).where(table.c.source == DocumentSource.SLACK.name)\n"
        "    ):\n"
        "        pass\n",
        "from onyx.configs.constants import DocumentSource\n\n\n"
        + _in_upgrade(
            "for row in bind.execute(sa.text('SELECT 1').bindparams("
            "source=DocumentSource.SLACK.name)):\n        pass"
        ),
        # An alias that only downgrade makes.
        "from onyx.configs.constants import DocumentSource\n\n\n"
        + _in_upgrade("for row in rows:\n        pass")
        + "\n\ndef downgrade() -> None:\n    rows = list(DocumentSource)\n",
        # A keyword argument is not followed, so a local helper is not either.
        "from onyx.configs.constants import DocumentSource\n\n\n"
        + _in_upgrade("for s in members(values=DocumentSource):\n        pass"),
        # Rows a query over an app model returns exist already.
        "from onyx.db.models import Connector\n\n\n"
        + _in_upgrade(
            "for c in session.query(Connector).filter(Connector.id.in_(ids)).all():\n"
            "        pass"
        ),
        # A local function named like an itertools one is not one.
        "from onyx.configs.constants import DocumentSource\n\n\n"
        + _in_upgrade("for s in chain(DocumentSource):\n        pass"),
        "from itertools import count\n\n\n"
        + _in_upgrade("for n in zip(count(), (1, 2)):\n        pass"),
        "from onyx.configs.constants import DocumentSource\n\n\n"
        + _in_upgrade(
            "for s in DocumentSource:  # migration-determinism: allow\n        pass"
        ),
    ],
)
def test_loops_over_revision_values_pass(source: str) -> None:
    assert check_migration_determinism.find_run_dependent_values(source) == []


def test_marker_exempts_only_its_own_value() -> None:
    source = (
        "def upgrade() -> None:\n    op.execute(\n"
        '        "INSERT INTO a VALUES (now())",  # migration-determinism: allow\n'
        '        "INSERT INTO b VALUES (now())",\n    )\n'
    )
    assert check_migration_determinism.find_run_dependent_values(source) == [4]


def test_only_the_downgrade_body_is_skipped() -> None:
    source = (
        'def upgrade() -> None:\n    op.execute("DELETE FROM tool")\n\n\n'
        "def downgrade() -> None:\n    op.bulk_insert(t, [{'id': uuid4()}])\n"
        "SEED_ID = uuid4()\n"
    )
    assert check_migration_determinism.find_run_dependent_values(source) == [7]


def test_module_level_helper_is_flagged() -> None:
    source = (
        "def _seed() -> None:\n    op.bulk_insert(t, [{'id': uuid4()}])\n\n\n"
        "def upgrade() -> None:\n    _seed()\n"
    )
    assert check_migration_determinism.find_run_dependent_values(source) == [2]


def _write_revision(
    versions: Path, revision: str, down_revision: str, body: str = "pass"
) -> Path:
    path = versions / f"{revision}_x.py"
    path.write_text(
        f'revision = "{revision}"\ndown_revision = {down_revision}\n\n\n'
        f"def upgrade() -> None:\n    {body}\n"
    )
    return path


@pytest.fixture
def versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """base -> aaa -> bbb and base -> ccc merge into the marker mmm."""
    directory = tmp_path.resolve() / "versions"
    directory.mkdir()
    monkeypatch.setattr(check_migration_determinism, "_VERSIONS_DIR", directory)
    monkeypatch.setattr(check_migration_determinism, "_RULE_LANDED_AT", _MARKER)
    (directory / "base_x.py").write_text(
        'revision = "base"\ndown_revision: None = None\n'
    )
    _write_revision(directory, "aaa", '"base"')
    _write_revision(directory, "bbb", '"aaa"')
    _write_revision(directory, "ccc", '"base"')
    _write_revision(directory, _MARKER, '("bbb", "ccc")')
    return directory


def test_chain_walk_exempts_the_marker_and_its_ancestors(versions: Path) -> None:
    _write_revision(versions, "new", f'"{_MARKER}"')
    assert check_migration_determinism.revisions_before_rule() == {
        "base",
        "aaa",
        "bbb",
        "ccc",
        _MARKER,
    }


def test_new_revision_with_generated_id_fails_naming_the_line(
    versions: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write_revision(
        versions, "new", f'"{_MARKER}"', "op.bulk_insert(t, [{'id': uuid4()}])"
    )
    assert check_migration_determinism.main([str(path)]) == 1
    assert f"{path}:6" in capsys.readouterr().out


def test_exempt_revision_passes(versions: Path) -> None:
    path = _write_revision(
        versions, "bbb", '"aaa"', "op.bulk_insert(t, [{'id': uuid4()}])"
    )
    assert check_migration_determinism.main([str(path)]) == 0


def test_new_deterministic_revision_passes(versions: Path) -> None:
    path = _write_revision(
        versions, "new", f'"{_MARKER}"', "op.bulk_insert(t, [{'id': 1}])"
    )
    assert check_migration_determinism.main([str(path)]) == 0


@pytest.mark.usefixtures("versions")
def test_files_outside_the_versions_dir_are_ignored(tmp_path: Path) -> None:
    other = tmp_path / "seed.py"
    other.write_text("SEED_ID = uuid4()\n")
    assert check_migration_determinism.main([str(other)]) == 0


def test_every_current_revision_is_exempt() -> None:
    paths = [
        str(path) for path in check_migration_determinism._VERSIONS_DIR.glob("*.py")
    ]
    assert paths
    assert check_migration_determinism.main(paths) == 0
