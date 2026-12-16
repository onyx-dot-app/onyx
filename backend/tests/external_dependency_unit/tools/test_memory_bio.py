"""`bio`: the remember planner's changes against real Postgres, with a
scripted planner model."""

import json
from collections.abc import Callable

import pytest
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.agents.tools import ToolInvocation
from onyx.db.memory import write_memory_file
from onyx.db.models import User
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.model_capabilities import ToolFamily
from onyx.llm.models import AssistantMessage, GenerationRequest, TextContent, ToolResult
from onyx.prompts.memory_dreaming import REMEMBER_HIDDEN_MEMORY
from onyx.tools.models import ToolContext
from onyx.tools.tool_implementations.memory.bio_tool import BioTool
from onyx.tools.tool_implementations.memory.memory_tool import (
    READING_OFF_CHANGE_MESSAGE,
)
from tests.external_dependency_unit.tools.conftest import memory_content
from tests.unit.onyx.agents.fakes import FakeModelClient

MEMORY = "- Prefers short answers\n- Lives in Berlin"


class Planner:
    """A scripted planner model that answers with `commands` and keeps
    each prompt."""

    def __init__(
        self,
        commands: list[dict[str, JsonValue]] | str,
        while_planning: Callable[[], None] = lambda: None,
        max_input_tokens: int = 200_000,
    ) -> None:
        self.reply = (
            commands
            if isinstance(commands, str)
            else json.dumps({"commands": commands})
        )
        self.while_planning = while_planning
        self.max_input_tokens = max_input_tokens
        self.prompts: list[str] = []

    def llm(self) -> FakeModelClient:
        def reply(
            request: GenerationRequest, _signal: CancellationSignal
        ) -> AssistantMessage:
            self.prompts.append(request.messages[-1].text)
            self.while_planning()
            return AssistantMessage(content=[TextContent(text=self.reply)])

        return FakeModelClient(
            reply, family=ToolFamily.OPENAI, max_input_tokens=self.max_input_tokens
        )


def _bio(user: User, planner: Planner, *, can_read: bool = True) -> BioTool:
    return BioTool(1, user.id, None, can_read, planner.llm())


def _run(bio: BioTool, new_information: str) -> ToolResult:
    result = bio.run(
        ToolInvocation(
            call_id="call-1",
            arguments={"new_information": new_information},
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult)
    return result


def test_bio_applies_the_planned_changes(user: User, db_session: Session) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    planner = Planner(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "- Lives in Oslo",
            },
            {
                "command": "append",
                "path": "places/oslo.md",
                "content": "- Flat in Grünerløkka",
            },
        ]
    )
    result = _run(_bio(user, planner), "The user moved from Berlin to Oslo")
    assert "- Lives in Berlin" in planner.prompts[0]
    assert "The user moved from Berlin to Oslo" in planner.prompts[0]
    assert not result.is_error
    assert result.text == "Saved to MEMORY.md, places/oslo.md."
    assert memory_content(user.id, "MEMORY.md", db_session) == (
        "- Prefers short answers\n- Lives in Oslo"
    )
    assert memory_content(user.id, "places/oslo.md", db_session) == (
        "- Flat in Grünerløkka"
    )
    assert len(planner.prompts) == 1


def test_a_removal_runs_without_approval(user: User, db_session: Session) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    write_memory_file(user.id, "people/ana.md", "- Ana leads design", None, db_session)
    planner = Planner(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "",
            },
            {"command": "delete", "path": "people/ana.md"},
        ]
    )
    bio = _bio(user, planner)
    assert bio.approval is None
    assert not _run(bio, "Forget where I live and everything about Ana").is_error
    assert memory_content(user.id, "MEMORY.md", db_session) == "- Prefers short answers"
    assert memory_content(user.id, "people/ana.md", db_session) is None
    assert len(planner.prompts) == 1


def test_a_plan_runs_only_on_the_files_it_read(user: User, db_session: Session) -> None:
    """A file changed while the planner planned: the plan was made against
    other text, so nothing is saved."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    changed = f"{MEMORY}\n- Has a cat"
    planner = Planner(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "",
            }
        ],
        while_planning=lambda: write_memory_file(
            user.id, "MEMORY.md", changed, None, db_session
        ),
    )
    result = _run(_bio(user, planner), "Forget where I live")
    assert result.is_error
    assert "Call bio again" in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == changed


def test_with_reading_off_the_planner_sees_no_file_and_adds(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    planner = Planner(
        [
            {"command": "append", "path": "MEMORY.md", "content": "- Lives in Oslo"},
            {"command": "create", "path": "places/oslo.md", "content": "- Flat"},
        ]
    )
    result = _run(_bio(user, planner, can_read=False), "The user lives in Oslo")
    assert REMEMBER_HIDDEN_MEMORY in planner.prompts[0]
    assert "Berlin" not in planner.prompts[0]
    assert not result.is_error
    assert "Berlin" not in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == (
        f"{MEMORY}\n- Lives in Oslo"
    )
    assert memory_content(user.id, "places/oslo.md", db_session) == "- Flat"


@pytest.mark.parametrize(
    "plan",
    [
        [],
        [
            {"command": "append", "path": "MEMORY.md", "content": "- Lives in Oslo"},
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "",
            },
        ],
    ],
    ids=["nothing_planned", "a_removal"],
)
def test_with_reading_off_a_plan_that_changes_memory_saves_nothing(
    user: User, db_session: Session, plan: list[dict[str, JsonValue]]
) -> None:
    """The model learns why, so it does not tell the user that the memory
    did not exist."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    result = _run(
        _bio(user, Planner(plan), can_read=False), "Forget that I live in Berlin"
    )
    assert result.is_error
    assert READING_OFF_CHANGE_MESSAGE in result.text
    assert "already holds" not in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY


@pytest.mark.parametrize("reply", ["not json", json.dumps({"commands": "x"})])
def test_a_failed_plan_saves_nothing(
    user: User, db_session: Session, reply: str
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    result = _run(_bio(user, Planner(reply)), "The user keeps bees")
    assert result.is_error
    assert "nothing was saved" in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY


def test_a_plan_with_a_failed_change_saves_nothing(
    user: User, db_session: Session
) -> None:
    """A move whose addition fails must not keep only its removal."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    planner = Planner(
        [
            {
                "command": "append",
                "path": "places/berlin.md",
                "content": "- Lives in Berlin 】【 since 2020",
            },
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "",
            },
        ]
    )
    result = _run(_bio(user, planner), "Move where I live to a topic file")
    assert result.is_error
    assert "nothing was saved" in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY
    assert memory_content(user.id, "places/berlin.md", db_session) is None


def test_a_plan_that_changes_a_file_the_planner_could_not_read_saves_nothing(
    user: User, db_session: Session
) -> None:
    """The plan's other changes can depend on that change, such as a move
    into the unread file."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    topic = "\n".join(f"- Project note {n} about the launch" for n in range(500))
    write_memory_file(user.id, "projects/launch.md", topic, None, db_session)
    planner = Planner(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "",
            },
            {
                "command": "str_replace",
                "path": "projects/launch.md",
                "old_str": "- Project note 0 about the launch",
                "new_str": "- Lives in Berlin",
            },
        ],
        max_input_tokens=8_000,
    )
    result = _run(_bio(user, planner), "Move where I live to the launch notes")
    assert topic not in planner.prompts[0]
    assert result.is_error
    assert "nothing was saved" in result.text
    assert "projects/launch.md could not be changed" in result.text
    assert memory_content(user.id, "projects/launch.md", db_session) == topic
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY


def test_bio_can_add_to_a_file_the_planner_could_not_read(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    topic = "\n".join(f"- Project note {n} about the launch" for n in range(500))
    write_memory_file(user.id, "projects/launch.md", topic, None, db_session)
    planner = Planner(
        [{"command": "append", "path": "projects/launch.md", "content": "- Ships May"}],
        max_input_tokens=8_000,
    )
    result = _run(_bio(user, planner), "The launch ships in May")
    assert not result.is_error
    assert memory_content(user.id, "projects/launch.md", db_session) == (
        f"{topic}\n- Ships May"
    )
