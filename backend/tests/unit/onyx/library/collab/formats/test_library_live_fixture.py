"""The change rows of the Playwright fixture of the live file page are what
the Markdown format gives for its texts. The spec adds them to the feed
answers, so a change of the format must show here first."""

import json
from pathlib import Path

from pydantic import BaseModel

from onyx.library.collab.formats.base import UnitChange
from onyx.library.collab.formats.markdown import MarkdownFormat

_FIXTURE = (
    Path(__file__).resolve().parents[7]
    / "web/tests/e2e/library/library_live_fixture.json"
)


class _Fixture(BaseModel):
    v1: str
    v2: str
    v3: str
    v2_changes: list[UnitChange]
    v3_changes: list[UnitChange]


def test_the_fixture_rows_are_the_format_changes() -> None:
    fixture = _Fixture.model_validate(json.loads(_FIXTURE.read_text()))
    markdown = MarkdownFormat()

    for old, new, rows in (
        (fixture.v1, fixture.v2, fixture.v2_changes),
        (fixture.v2, fixture.v3, fixture.v3_changes),
    ):
        changes = markdown.changes(old.encode(), new.encode())
        assert list(changes.changes) == rows
        assert changes.total == len(rows)
