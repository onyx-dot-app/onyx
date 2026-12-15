"""`bio`: the remember planner's changes against real Postgres, with a
scripted planner model."""

import json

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
from onyx.tools.tool_implementations.memory.memory_tool import MemoryRemovals
from tests.external_dependency_unit.tools.conftest import memory_content
from tests.unit.onyx.agents.fakes import FakeModelClient

MEMORY = "- Prefers short answers\n- Lives in Berlin"


class Planner:
    """A scripted planner model that answers with `commands` and keeps
    each prompt."""

    def __init__(self, commands: list[dict[str, JsonValue]] | str) -> None:
        self.reply = (
            commands
            if isinstance(commands, str)
            else json.dumps({"commands": commands})
        )
        self.prompts: list[str] = []

    def llm(self) -> FakeModelClient:
        def reply(
            request: GenerationRequest, _signal: CancellationSignal
        ) -> AssistantMessage:
            self.prompts.append(request.messages[-1].text)
            return AssistantMessage(content=[TextContent(text=self.reply)])

        return FakeModelClient(reply, family=ToolFamily.OPENAI)


def _bio(
    user: User,
    planner: Planner,
    *,
    can_read: bool = True,
    removals: MemoryRemovals = "ask",
) -> BioTool:
    return BioTool(1, user.id, None, removals, can_read, planner.llm())


def _prepare(bio: BioTool, text: str) -> dict[str, JsonValue]:
    return bio.prepare_arguments(
        "call-1", {"new_information": text}, CancellationSignal(), run_id=None
    )


def _run(bio: BioTool, arguments: dict[str, JsonValue]) -> ToolResult:
    result = bio.run(
        ToolInvocation(
            call_id="call-1",
            arguments=arguments,
            arguments_prepared=True,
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
    bio = _bio(user, planner)
    prepared = _prepare(bio, "The user moved from Berlin to Oslo")
    assert "- Lives in Berlin" in planner.prompts[0]
    assert "The user moved from Berlin to Oslo" in planner.prompts[0]
    # An update and an addition remove nothing, so they ask nothing.
    assert bio.approval_details(prepared) is None
    result = _run(bio, prepared)
    assert not result.is_error
    assert result.text == "Saved to MEMORY.md, places/oslo.md."
    assert memory_content(user.id, "MEMORY.md", db_session) == (
        "- Prefers short answers\n- Lives in Oslo"
    )
    assert memory_content(user.id, "places/oslo.md", db_session) == (
        "- Flat in Grünerløkka"
    )
    assert len(planner.prompts) == 1


def test_a_removal_shows_its_entries_and_runs_once_approved(
    user: User, db_session: Session
) -> None:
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
    prepared = _prepare(bio, "Forget where I live and everything about Ana")
    details = bio.approval_details(prepared)
    assert details is not None
    assert details.payload == {
        "remember": "Forget where I live and everything about Ana",
        "remove": ["Lives in Berlin", "Ana leads design"],
    }
    assert not _run(bio, prepared).is_error
    assert memory_content(user.id, "MEMORY.md", db_session) == "- Prefers short answers"
    assert memory_content(user.id, "people/ana.md", db_session) is None
    assert len(planner.prompts) == 1


def test_a_plan_runs_only_on_the_files_it_read(user: User, db_session: Session) -> None:
    """A file changed while the call waited for approval: the plan no longer
    matches what the user approved, so nothing is saved."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    planner = Planner(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "",
            }
        ]
    )
    bio = _bio(user, planner)
    prepared = _prepare(bio, "Forget where I live")
    changed = f"{MEMORY}\n- Has a cat"
    write_memory_file(user.id, "MEMORY.md", changed, None, db_session)
    result = _run(bio, prepared)
    assert result.is_error
    assert "Call bio again" in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == changed


def test_with_nobody_to_ask_a_removing_plan_saves_nothing(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    planner = Planner(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "",
            }
        ]
    )
    bio = _bio(user, planner, removals="refuse")
    result = _run(bio, _prepare(bio, "Forget where I live"))
    assert result.is_error
    assert "Nobody can approve" in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY


def test_with_reading_off_the_planner_sees_no_file_and_only_adds(
    user: User, db_session: Session
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    planner = Planner(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "- Lives in Oslo",
            },
            {"command": "append", "path": "MEMORY.md", "content": "- Lives in Oslo"},
        ]
    )
    bio = _bio(user, planner, can_read=False)
    prepared = _prepare(bio, "The user lives in Oslo")
    assert REMEMBER_HIDDEN_MEMORY in planner.prompts[0]
    assert "Berlin" not in planner.prompts[0]
    result = _run(bio, prepared)
    assert not result.is_error
    assert "Berlin" not in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == (
        f"{MEMORY}\n- Lives in Oslo"
    )


def test_with_reading_off_a_plan_without_additions_saves_nothing(
    user: User, db_session: Session
) -> None:
    """The planner cannot see memory, so an empty plan says nothing about
    what memory holds."""
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    planner = Planner(
        [
            {
                "command": "str_replace",
                "path": "MEMORY.md",
                "old_str": "- Lives in Berlin",
                "new_str": "- Lives in Oslo",
            }
        ]
    )
    bio = _bio(user, planner, can_read=False)
    result = _run(bio, _prepare(bio, "The user lives in Oslo"))
    assert result.is_error
    assert "nothing was saved" in result.text
    assert "already holds" not in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY


@pytest.mark.parametrize("reply", ["not json", json.dumps({"commands": "x"})])
def test_a_failed_plan_saves_nothing(
    user: User, db_session: Session, reply: str
) -> None:
    write_memory_file(user.id, "MEMORY.md", MEMORY, None, db_session)
    bio = _bio(user, Planner(reply))
    result = bio.run(
        ToolInvocation(
            call_id="call-1",
            arguments={"new_information": "The user keeps bees"},
            cancellation=CancellationSignal(),
            update=lambda _progress: None,
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult)
    assert result.is_error
    assert "nothing was saved" in result.text
    assert memory_content(user.id, "MEMORY.md", db_session) == MEMORY
