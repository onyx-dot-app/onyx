"""The hosted-page built-in skill: which chats get it, and that its text
states the limits, guide modules and libraries that the code has."""

import re
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from onyx.server.query_and_chat.chat_backend import HOSTED_PAGE_MAX_BYTES
from onyx.skills.built_in import BUILT_IN_SKILLS, HOSTED_PAGE_SKILL_ID
from onyx.tools.constants import SHOW_WIDGET_TOOL_NAME
from onyx.tools.tool_implementations.widgets.models import WIDGET_MODULES
from onyx.tools.tool_implementations.widgets.widget_tools import WIDGET_GUIDANCE

_SKILL = BUILT_IN_SKILLS[HOSTED_PAGE_SKILL_ID]
_SKILL_MD = (_SKILL.source_dir / "SKILL.md").read_text(encoding="utf-8")
_CHECKER = (_SKILL.source_dir / "scripts" / "check_page.js").read_text(encoding="utf-8")
_TEMPLATE = (_SKILL.source_dir / "template.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("enabled", [True, False])
def test_a_chat_gets_the_skill_only_while_hosted_pages_are_on(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    monkeypatch.setattr(
        "onyx.skills.built_in.load_hosted_pages_enabled", lambda: enabled
    )
    assert _SKILL.is_available(Mock(spec=Session)) is enabled


def test_the_skill_needs_the_sandbox_and_the_visuals_guide() -> None:
    """It writes a file in the VM, and sends the agent to the guide that comes
    with show_widget."""
    assert _SKILL.needs_sandbox
    assert _SKILL.requires_tool == SHOW_WIDGET_TOOL_NAME


def test_the_size_limit_in_the_skill_is_the_routes_limit() -> None:
    megabytes = HOSTED_PAGE_MAX_BYTES >> 20
    assert f"at most {megabytes} MiB" in _SKILL_MD
    assert f"const MAX_BYTES = {megabytes} * 1024 * 1024;" in _CHECKER


def test_the_guide_modules_in_the_skill_exist() -> None:
    step = next(
        line for line in _SKILL_MD.splitlines() if "Read the design guide" in line
    )
    named = re.findall(r"`(\w+)` for ", step)
    assert named
    assert set(named) <= set(WIDGET_MODULES)


def test_the_libraries_in_the_skill_are_the_guides() -> None:
    """The skill, its checker and its template name the library tags that the
    visuals guide gives."""
    guide = set(
        re.findall(r'src="(/widget-libs/[\w.-]+\.js)"', WIDGET_GUIDANCE["core"])
    )
    assert guide
    assert set(re.findall(r"`(/widget-libs/[\w.-]+\.js)`", _SKILL_MD)) == guide
    assert set(re.findall(r'"(/widget-libs/[\w.-]+\.js)"', _CHECKER)) == guide
    assert set(re.findall(r'src="(/widget-libs/[\w.-]+\.js)"', _TEMPLATE)) <= guide
