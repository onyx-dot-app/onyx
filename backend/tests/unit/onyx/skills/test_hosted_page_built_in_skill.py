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
from onyx.integrations.models import INTEGRATION_ENTRY_ID_PREFIX
from onyx.integrations.page_requests import (
    PAGE_REQUEST_ARGUMENTS_MAX_BYTES,
    PAGE_REQUESTS_MAX,
    PageRequestSpec,
)
from onyx.skills.built_in import BUILT_IN_SKILLS, HOSTED_PAGE_SKILL_ID
from onyx.tools.constants import SHOW_WIDGET_TOOL_NAME, WIDGET_GUIDE_TOOL_NAMES
from onyx.tools.tool_implementations.code_mode.stubs import MAX_TOOL_ARGUMENT_BYTES

_SKILL = BUILT_IN_SKILLS[HOSTED_PAGE_SKILL_ID]
_SKILL_MD = (_SKILL.source_dir / "SKILL.md").read_text(encoding="utf-8")
_GUIDE = _SKILL.source_dir / "guide"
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


def test_the_data_request_rules_in_the_skill_are_the_tools() -> None:
    assert f"at most {PAGE_REQUESTS_MAX} data requests" in _SKILL_MD
    assert f"at most {PAGE_REQUEST_ARGUMENTS_MAX_BYTES >> 10} KB" in _SKILL_MD
    assert f"`{INTEGRATION_ENTRY_ID_PREFIX}<number>`" in _SKILL_MD
    for argument in ("data_requests", *PageRequestSpec.model_fields):
        assert f"`{argument}`" in _SKILL_MD, argument


def test_the_skill_names_each_guide_file() -> None:
    step = next(
        line for line in _SKILL_MD.splitlines() if "Read the design guide" in line
    )
    named = re.findall(r"([\w]+\.md)`", step)
    assert sorted(named) == sorted(path.name for path in _GUIDE.iterdir())


def test_the_skill_and_its_guides_name_no_removed_tool() -> None:
    texts = [_SKILL_MD, *(path.read_text("utf-8") for path in _GUIDE.iterdir())]
    for name in (SHOW_WIDGET_TOOL_NAME, *WIDGET_GUIDE_TOOL_NAMES):
        assert not [text for text in texts if name in text], name


def test_the_libraries_in_the_skill_are_the_guides() -> None:
    core = (_GUIDE / "core.md").read_text(encoding="utf-8")
    guide = set(re.findall(r'src="(/widget-libs/[\w.-]+\.js)"', core))
    assert guide
    assert set(re.findall(r"`(/widget-libs/[\w.-]+\.js)`", _SKILL_MD)) == guide
    assert set(re.findall(r'"(/widget-libs/[\w.-]+\.js)"', _CHECKER)) == guide
    assert set(re.findall(r'src="(/widget-libs/[\w.-]+\.js)"', _TEMPLATE)) <= guide


def test_the_template_is_in_the_page_look() -> None:
    assert '<main class="page">' in _TEMPLATE
    # The page look fills the window, and the frame runs the tabs.
    assert "max-width" not in _TEMPLATE.split("</style>")[0].split("@media")[0]
    tabs = re.findall(r'role="tab"[^>]*aria-controls="([\w-]+)"', _TEMPLATE)
    assert len(tabs) > 1
    panels = re.findall(r'role="tabpanel" id="([\w-]+)"', _TEMPLATE)
    assert tabs == panels
    assert 'addEventListener("click"' not in _TEMPLATE


def test_the_checker_knows_the_classes_of_the_page_layout() -> None:
    layout = _SKILL_MD.split("## Page layout")[1].split("```html")[0]
    rows = re.findall(r"^\| ([^|]+) \|", layout, flags=re.MULTILINE)

    def names(constant: str) -> set[str]:
        return set(
            re.findall(r'"([a-z0-9-]+)"', _CHECKER.split(constant)[1].split("]);")[0])
        )

    named = {
        name
        for row in rows
        for cell in re.findall(r"`([a-z -]+)`", row)
        for name in cell.split()
    } - names("BASE_ELEMENTS")
    assert {"pill", "dashed", "legend"} <= named
    assert named <= names("ONYX_CLASSES")
