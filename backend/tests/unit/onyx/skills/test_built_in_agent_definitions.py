"""A built-in plugin ships agent definitions in ``agents/<name>.md``."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from onyx.chat.restoration import restore_subagent
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    BuiltInSkillDefinition,
    BuiltInSkillRegistry,
    PlainBuiltInProvider,
    built_in_agent_definition,
)
from onyx.tools.constants import INTERNAL_SEARCH_TOOL_NAME, OPEN_URL_TOOL_NAME
from onyx.tools.tool_implementations.subagents.models import ChatConfiguration

_RESEARCHER = f"""---
name: researcher
description: Researches one question.
tools: {INTERNAL_SEARCH_TOOL_NAME}, {OPEN_URL_TOOL_NAME}
disallowedTools: [{OPEN_URL_TOOL_NAME}]
maxTurns: 9
model: haiku
hooks:
  PreToolUse: []
---

Research the one question you get.
"""


@pytest.fixture
def plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A built-in plugin named research, with one skill."""
    plugin = tmp_path / "research"
    skill = plugin / "skills" / "run"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: run\ndescription: Runs research.\n---\nRun it.\n"
    )
    (plugin / "agents").mkdir()
    monkeypatch.setattr("onyx.skills.built_in.BUILTIN_SKILLS_PATH", tmp_path)
    return plugin


def test_a_definition_holds_the_fields_onyx_honors(plugin: Path) -> None:
    (plugin / "agents" / "researcher.md").write_text(_RESEARCHER)
    # Onyx runs no hooks: a plugin's hooks are ignored.
    (plugin / "hooks").mkdir()
    (plugin / "hooks" / "hooks.json").write_text('{"hooks": {}}')

    registry = BuiltInSkillRegistry([PlainBuiltInProvider(skill_id="research")])

    (agent,) = registry.definitions_by_skill_id["research"].agents
    assert agent.address == "onyx:research:researcher"
    assert agent.description == "Researches one question."
    assert agent.prompt == "Research the one question you get."
    assert agent.tools == {INTERNAL_SEARCH_TOOL_NAME, OPEN_URL_TOOL_NAME}
    assert agent.max_turns == 9
    assert agent.offers({INTERNAL_SEARCH_TOOL_NAME})
    # The denylist wins, under any of the tool's names.
    assert not agent.offers({OPEN_URL_TOOL_NAME, "web_fetch"})
    assert not agent.offers({"web_search"})


def test_a_built_in_without_agents_has_none(plugin: Path) -> None:
    assert BuiltInSkillDefinition(built_in_skill_id=plugin.name).agents == ()


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (_RESEARCHER.replace(OPEN_URL_TOOL_NAME, "telepathy"), "telepathy"),
        (_RESEARCHER.replace("name: researcher", "name: writer"), "file name"),
        (_RESEARCHER.replace("maxTurns: 9", "maxTurns: 0"), "max_turns|maxTurns"),
    ],
)
def test_the_registry_refuses_a_definition_it_cannot_run(
    plugin: Path, content: str, error: str
) -> None:
    (plugin / "agents" / "researcher.md").write_text(content)

    with pytest.raises(ValueError, match=error):
        BuiltInSkillRegistry([PlainBuiltInProvider(skill_id="research")])


def test_a_saved_agent_whose_type_is_gone_is_not_restored() -> None:
    history = Mock(
        configuration=ChatConfiguration(kind="chat"), agent_type="onyx:gone:agent"
    )

    with pytest.raises(ValueError, match="type is no longer available"):
        restore_subagent(
            history, 1, setup=Mock(), llm=Mock(), tools=[], inject_memories=False
        )


def test_a_definition_is_found_by_its_address(
    plugin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (plugin / "agents" / "researcher.md").write_text(_RESEARCHER)
    definition = BuiltInSkillDefinition(built_in_skill_id=plugin.name)
    monkeypatch.setitem(BUILT_IN_SKILLS, plugin.name, definition)

    assert built_in_agent_definition("onyx:research:researcher") in definition.agents
    assert built_in_agent_definition("onyx:research:writer") is None
