import re
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from onyx.db.hosted_page import HOSTED_PAGE_MAX_BYTES
from onyx.db.hosted_page_data import (
    HOSTED_PAGE_DATA_MAX_BYTES,
    HOSTED_PAGE_DATA_MAX_DEPTH,
    HOSTED_PAGE_DATA_MAX_NAMES,
    HOSTED_PAGE_DATA_NAME_RULE,
    HOSTED_PAGE_DATA_VALUE_MAX_BYTES,
)
from onyx.skills.built_in import BUILT_IN_SKILLS, HOSTED_PAGE_SKILL_ID
from onyx.tools.tool_implementations.code_mode.stubs import MAX_TOOL_ARGUMENT_BYTES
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


def test_the_size_limit_in_the_skill_is_the_routes_limit() -> None:
    megabytes = HOSTED_PAGE_MAX_BYTES >> 20
    assert f"at most {megabytes} MiB" in _SKILL_MD
    assert f"const MAX_BYTES = {megabytes} * MIB;" in _CHECKER


def test_the_saved_data_limits_in_the_skill_are_the_stores() -> None:
    rule = next(
        line for line in _SKILL_MD.splitlines() if line.startswith("- **Names and")
    )
    assert HOSTED_PAGE_DATA_NAME_RULE in rule.replace("`", "")
    assert (
        f"at most {HOSTED_PAGE_DATA_VALUE_MAX_BYTES >> 20} MiB and "
        f"{HOSTED_PAGE_DATA_MAX_DEPTH} levels"
    ) in rule
    assert (
        f"at most {HOSTED_PAGE_DATA_MAX_NAMES} names and "
        f"{HOSTED_PAGE_DATA_MAX_BYTES >> 20} MiB"
    ) in rule
    # The agent's own write goes through code mode, which holds less.
    assert (
        f"One write from you carries at most {MAX_TOOL_ARGUMENT_BYTES >> 10} KiB"
    ) in _SKILL_MD


def test_the_guide_modules_in_the_skill_exist() -> None:
    step = next(
        line for line in _SKILL_MD.splitlines() if "Read the design guide" in line
    )
    named = re.findall(r"`(\w+)` (?:only )?for ", step)
    assert named
    assert set(named) <= set(WIDGET_MODULES)


def test_the_libraries_in_the_skill_are_the_guides() -> None:
    guide = set(
        re.findall(r'src="(/widget-libs/[\w.-]+\.js)"', WIDGET_GUIDANCE["core"])
    )
    assert guide
    assert set(re.findall(r"`(/widget-libs/[\w.-]+\.js)`", _SKILL_MD)) == guide
    assert set(re.findall(r'"(/widget-libs/[\w.-]+\.js)"', _CHECKER)) == guide
    assert set(re.findall(r'src="(/widget-libs/[\w.-]+\.js)"', _TEMPLATE)) <= guide
