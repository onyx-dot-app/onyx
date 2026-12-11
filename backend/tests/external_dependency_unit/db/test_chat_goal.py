from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.agents.models import ExecutionStatus, InputSource, RunStatus, StepRecord
from onyx.agents.tools import ToolInvocation
from onyx.chat.goal_models import GoalRunSettings, GoalView
from onyx.chat.models import ResponseRecord
from onyx.configs.constants import MessageType
from onyx.db.chat_goal import (
    control_goal,
    create_goal,
    get_goal,
    report_goal,
    stop_goal_work__no_commit,
)
from onyx.db.chat_inputs import read_chat_inbox
from onyx.db.chat_response import write_response_items
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.goal_dispatch import (
    claim_automatic_turn,
    goal_run_settings,
    next_root_turn,
)
from onyx.db.models import ChatGoal, ChatGoalTurn, ChatInput, ChatMessage, ChatSession
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import AssistantMessage, ToolCall, ToolResult, Usage
from onyx.llm.override_models import LLMOverride
from onyx.tools.models import ToolContext, ToolOptions
from onyx.tools.tool_implementations.goals import CreateGoalTool, UpdateGoalTool
from tests.external_dependency_unit.conftest import MakeTestUser

SETTINGS = GoalRunSettings(
    model=LLMOverride(model_configuration_id=41, temperature=0.3),
    tool_options=ToolOptions(allowed=[]),
)


@pytest.fixture
def goal_branch(
    db_session: Session, make_test_user: MakeTestUser
) -> tuple[UUID, int, int]:
    owner = make_test_user("chat-goal")
    chat = ChatSession(user_id=owner.id)
    db_session.add(chat)
    db_session.flush()
    question = ChatMessage(
        chat_session_id=chat.id,
        message="Reconcile both lists",
        token_count=3,
        message_type=MessageType.USER,
    )
    db_session.add(question)
    db_session.flush()
    answers = [
        ChatMessage(
            chat_session_id=chat.id,
            parent_message_id=question.id,
            message="",
            token_count=0,
            message_type=MessageType.ASSISTANT,
        )
        for _ in range(2)
    ]
    db_session.add_all(answers)
    db_session.flush()
    question.latest_child_message_id = answers[0].id
    db_session.commit()
    return chat.id, answers[0].id, answers[1].id


def test_goal_lifecycle_is_scoped_to_branch_and_revision(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat, answer, sibling = goal_branch
    with pytest.raises(ValueError, match="selected conversation"):
        create_goal(db_session, chat, sibling, "Reconcile", settings=SETTINGS)
    goal = create_goal(db_session, chat, answer, "Reconcile", 1000, settings=SETTINGS)
    assert goal == create_goal(
        db_session, chat, answer, "Reconcile", 1000, settings=SETTINGS
    )
    assert get_goal(db_session, chat, sibling) is None
    assert db_session.get_one(ChatGoalTurn, answer).goal_id == goal.id

    paused = control_goal(db_session, chat, answer, goal.id, goal.revision, "pause")
    with pytest.raises(ValueError, match="changed"):
        control_goal(db_session, chat, answer, goal.id, goal.revision, "resume")
    with pytest.raises(ValueError, match="no active goal"):
        report_goal(db_session, chat, answer, "complete", "Done", ["Results"])
    resumed = control_goal(db_session, chat, answer, goal.id, paused.revision, "resume")
    with pytest.raises(ValueError, match="evidence"):
        report_goal(db_session, chat, answer, "complete", "Done", [])
    completed = report_goal(
        db_session,
        chat,
        answer,
        "complete",
        "Every row is accounted for",
        ["Report rows 1–10 matched the input totals"],
    )
    repeated = report_goal(
        db_session, chat, answer, "complete", completed.reason or "", completed.evidence
    )
    assert repeated == completed
    assert completed.revision == resumed.revision + 1
    assert completed.remaining_tokens == 1000
    assert get_goal(db_session, chat, answer) == completed
    cleared = control_goal(
        db_session, chat, answer, goal.id, completed.revision, "clear"
    )
    assert cleared.status == "cleared"


def test_duplicate_create_is_atomic(goal_branch: tuple[UUID, int, int]) -> None:
    chat, answer, _ = goal_branch
    writers = Barrier(2)

    def create() -> GoalView:
        with get_session_with_current_tenant() as db:
            writers.wait(timeout=10)
            goal = create_goal(db, chat, answer, "Reconcile", settings=SETTINGS)
            db.commit()
            return goal

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(create)
        two = pool.submit(create)
        assert one.result(timeout=20) == two.result(timeout=20)


def test_child_result_inherits_goal_settings_and_cannot_bypass_budget(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat_id, answer, _ = goal_branch
    chat = db_session.get_one(ChatSession, chat_id)
    root = db_session.get_one(ChatMessage, answer)
    root.response_status = RunStatus.RUNNING
    goal = create_goal(
        db_session, chat_id, answer, "Reconcile", token_budget=10, settings=SETTINGS
    )
    root.response_status = RunStatus.COMPLETE
    chat.current_alternate_model = "Changed__provider__different__mc:72"
    chat.tool_options = ToolOptions()
    agent = ChatSession(user_id=chat.user_id, spawned_by_message_id=answer)
    db_session.add(agent)
    db_session.flush()
    result = ChatMessage(
        chat_session_id=agent.id,
        message="Done",
        token_count=1,
        message_type=MessageType.ASSISTANT,
        response_status=RunStatus.COMPLETE,
    )
    db_session.add(result)
    db_session.flush()
    db_session.add(
        ChatInput(
            recipient_session_id=chat_id,
            message_id=str(uuid4()),
            source=InputSource.AGENT_RESULT,
            source_response_id=result.id,
            root_response_id=answer,
            content="Done",
        )
    )
    db_session.commit()

    inbox = read_chat_inbox(db_session, chat_id)
    assert inbox.next_turn is not None and inbox.next_turn.message is None
    work, _ = next_root_turn(db_session, inbox)
    assert work is not None and work.goal_id == goal.id
    assert goal_run_settings(db_session, goal.id) == SETTINGS
    claim_automatic_turn(db_session, chat_id, work)
    db_session.get_one(ChatGoal, goal.id).tokens_used = 10
    with pytest.raises(OnyxError, match="no longer next"):
        claim_automatic_turn(db_session, chat_id, work)
    db_session.commit()
    assert db_session.get_one(ChatGoal, goal.id).status == "budget_limited"
    inbox = read_chat_inbox(db_session, chat_id)
    assert not inbox.results[0].wakes_recipient
    assert next_root_turn(db_session, inbox)[0] is None

    # A result of an unrelated turn can still wake the chat on this tip.
    question_id = root.parent_message_id
    assert question_id is not None
    other = ChatMessage(
        chat_session_id=chat_id,
        message="Earlier",
        token_count=1,
        message_type=MessageType.ASSISTANT,
        response_status=RunStatus.COMPLETE,
    )
    db_session.add(other)
    db_session.flush()
    question = db_session.get_one(ChatMessage, question_id)
    question.parent_message_id = other.id
    other.latest_child_message_id = question.id
    row = db_session.query(ChatInput).filter_by(source_response_id=result.id).one()
    row.root_response_id = other.id
    db_session.commit()
    unrelated = read_chat_inbox(db_session, chat_id)
    assert unrelated.results[0].wakes_recipient
    assert next_root_turn(db_session, unrelated)[0] == unrelated.next_turn
    assert unrelated.next_turn is not None and unrelated.next_turn.goal_id is None


def test_goal_dispatch_rechecks_revision_and_waits_for_input(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat, answer, _ = goal_branch
    db_session.get_one(ChatMessage, answer).response_status = RunStatus.COMPLETE
    goal = create_goal(db_session, chat, answer, "Reconcile", settings=SETTINGS)
    inbox = read_chat_inbox(db_session, chat)
    work, _ = next_root_turn(db_session, inbox)
    assert work is not None
    assert work.goal_id == goal.id

    inbox.waiting_response_ids.append(answer)
    assert next_root_turn(db_session, inbox)[0] is None

    paused = control_goal(db_session, chat, answer, goal.id, goal.revision, "pause")
    control_goal(db_session, chat, answer, goal.id, paused.revision, "resume")
    with pytest.raises(OnyxError, match="no longer next"):
        claim_automatic_turn(db_session, chat, work)
    next_work, _ = next_root_turn(db_session, read_chat_inbox(db_session, chat))
    assert next_work is not None
    assert next_work.goal_revision != work.goal_revision
    claim_automatic_turn(db_session, chat, next_work)


def test_goal_budget_ends_automatic_work(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat, answer, _ = goal_branch
    db_session.get_one(ChatMessage, answer).response_status = RunStatus.COMPLETE
    goal = create_goal(
        db_session, chat, answer, "Reconcile", token_budget=10, settings=SETTINGS
    )
    db_session.get_one(ChatGoal, goal.id).tokens_used = 10
    assert next_root_turn(db_session, read_chat_inbox(db_session, chat))[0] is None
    db_session.commit()
    observed = get_goal(db_session, chat, answer)
    assert observed is not None
    assert observed.status == "budget_limited"
    assert observed.remaining_tokens == 0


@pytest.mark.parametrize("recover_first", [True, False])
def test_switching_branches_releases_goal_and_allows_an_independent_goal(
    db_session: Session, goal_branch: tuple[UUID, int, int], recover_first: bool
) -> None:
    chat, first, sibling = goal_branch
    prior = create_goal(db_session, chat, first, "Compare invoices", settings=SETTINGS)
    db_session.commit()
    parent_id = db_session.get_one(ChatMessage, first).parent_message_id
    assert parent_id is not None
    db_session.get_one(ChatMessage, parent_id).latest_child_message_id = sibling
    db_session.commit()
    if recover_first:
        assert next_root_turn(db_session, read_chat_inbox(db_session, chat))[0] is None
        db_session.commit()
        assert db_session.get_one(ChatGoal, prior.id).status == "paused"
    second = create_goal(
        db_session, chat, sibling, "Verify purchase orders", settings=SETTINGS
    )
    assert second.id != prior.id
    old = get_goal(db_session, chat, first)
    assert old is not None and old.status == "paused"
    assert old.reason and "branch" in old.reason
    assert get_goal(db_session, chat, sibling) == second


@pytest.mark.parametrize("adopted", [False, True], ids=["create", "resume"])
def test_goal_adopts_saved_usage_and_retries_compaction_without_double_charging(
    db_session: Session, goal_branch: tuple[UUID, int, int], adopted: bool
) -> None:
    chat, answer, _ = goal_branch
    response = db_session.get_one(ChatMessage, answer)
    paused = None
    if adopted:
        goal = create_goal(db_session, chat, answer, "Reconcile", settings=SETTINGS)
        paused = control_goal(db_session, chat, answer, goal.id, goal.revision, "pause")
        successor = ChatMessage(
            chat_session_id=chat,
            parent_message_id=answer,
            message="",
            token_count=0,
            message_type=MessageType.ASSISTANT,
            response_status=RunStatus.RUNNING,
        )
        db_session.add(successor)
        db_session.flush()
        response.latest_child_message_id = successor.id
        response = successor
    record = ResponseRecord(
        run_id=str(response.id),
        status=RunStatus.COMPLETE,
        steps=[
            StepRecord(
                input_messages=[],
                message=AssistantMessage(
                    id=f"goal-step-{response.id}",
                    usage=Usage(
                        prompt_tokens=8,
                        completion_tokens=2,
                        total_tokens=10,
                        cache_creation_input_tokens=0,
                        cache_read_input_tokens=0,
                    ),
                ),
                generation_status=ExecutionStatus.COMPLETE,
                tools={},
            )
        ],
    )
    record.steps[0].message.content = [
        ToolCall(id="spawn", name="spawn_agent", arguments={})
    ]
    record.compaction_tokens = 7
    write_response_items(db_session, response, record, {})
    worker = ChatSession(spawned_by_message_id=response.id)
    db_session.add(worker)
    db_session.flush()
    [spawn] = response.tool_calls or []
    instruction = ChatMessage(
        chat_session_id=worker.id,
        invoking_tool_call_id=spawn.id,
        message="Check a source",
        token_count=3,
        message_type=MessageType.USER,
    )
    db_session.add(instruction)
    db_session.flush()
    worker_response = ChatMessage(
        chat_session_id=worker.id,
        parent_message_id=instruction.id,
        message="",
        token_count=0,
        message_type=MessageType.ASSISTANT,
        response_status=RunStatus.RUNNING,
    )
    db_session.add(worker_response)
    db_session.flush()
    worker_record = ResponseRecord(
        run_id=str(worker_response.id),
        parent_run_id=str(response.id),
        status=RunStatus.RUNNING,
        compaction_tokens=2,
        steps=[
            StepRecord(
                message=AssistantMessage(
                    id=f"goal-worker-{worker_response.id}",
                    usage=record.steps[0].message.usage,
                ),
                generation_status=ExecutionStatus.COMPLETE,
            )
        ],
    )
    write_response_items(db_session, worker_response, worker_record, {})
    db_session.add(
        ChatInput(
            recipient_session_id=chat,
            root_response_id=response.id,
            source=InputSource.AGENT_RESULT,
            source_response_id=worker_response.id,
            message_id=str(uuid4()),
            content="",
        )
    )
    db_session.commit()
    if paused is None:
        goal = create_goal(
            db_session, chat, response.id, "Reconcile", settings=SETTINGS
        )
    else:
        goal = control_goal(
            db_session, chat, response.id, paused.id, paused.revision, "resume"
        )
    db_session.commit()
    assert goal.tokens_used == 29
    binding = db_session.get_one(ChatGoalTurn, response.id)
    assert binding.goal_id == goal.id and not binding.automatic
    # A paid summary belongs to the run snapshot, including after a save rolls back.
    record.compaction_tokens += 13
    write_response_items(db_session, response, record, {})
    db_session.rollback()
    assert db_session.get_one(ChatGoal, goal.id).tokens_used == 29
    next_step = record.steps[0].model_copy(deep=True)
    next_step.message.id = f"goal-follow-up-{response.id}"
    next_step.message.content = []
    record.steps.append(next_step)
    for _ in range(2):
        write_response_items(db_session, response, record, {})
        db_session.commit()
    assert db_session.get_one(ChatGoal, goal.id).tokens_used == 52
    control_goal(db_session, chat, response.id, goal.id, goal.revision, "pause")
    assert stop_goal_work__no_commit(db_session, chat, goal.id) == [worker_response.id]


@pytest.mark.parametrize("research", [False, True])
def test_create_and_resume_require_eligible_selected_response(
    db_session: Session, goal_branch: tuple[UUID, int, int], research: bool
) -> None:
    chat, first, _ = goal_branch
    active = create_goal(
        db_session, chat, first, "Reconcile invoices", settings=SETTINGS
    )
    paused = control_goal(db_session, chat, first, active.id, active.revision, "pause")
    tip = db_session.get_one(ChatMessage, first)
    tip.is_multi_model_response = not research
    tip.is_deep_research = research
    db_session.flush()
    with pytest.raises(ValueError, match="single-model"):
        create_goal(db_session, chat, first, "Verify sources", settings=SETTINGS)
    with pytest.raises(ValueError, match="single-model"):
        control_goal(db_session, chat, first, active.id, paused.revision, "resume")


def test_model_can_pause_only_its_own_current_response(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat, answer, sibling = goal_branch
    goal = create_goal(db_session, chat, answer, "Reconcile", settings=SETTINGS)
    db_session.commit()
    invocation = ToolInvocation(
        call_id="pause",
        arguments={"status": "paused", "reason": "User requested a pause."},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )
    stale = UpdateGoalTool(chat, sibling, "UTC", SETTINGS).run(
        invocation, ToolContext()
    )
    assert isinstance(stale, ToolResult) and stale.is_error
    assert "no active goal" in stale.text
    result = UpdateGoalTool(chat, answer, "UTC", SETTINGS).run(
        invocation, ToolContext()
    )
    assert isinstance(result, ToolResult) and not result.is_error
    paused = GoalView.model_validate_json(result.text)
    assert paused.id == goal.id and paused.revision == goal.revision + 1
    assert paused.status == "paused"
    assert next_root_turn(db_session, read_chat_inbox(db_session, chat))[0] is None


def test_goal_captures_the_creating_tools_model_and_tool_scope(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat_id, answer, _ = goal_branch
    result = CreateGoalTool(chat_id, answer, "UTC", SETTINGS).run(
        ToolInvocation(
            call_id="create",
            arguments={"objective": "Reconcile"},
            cancellation=CancellationSignal(),
            update=lambda _: None,
        ),
        ToolContext(),
    )
    assert isinstance(result, ToolResult) and not result.is_error, result
    goal = GoalView.model_validate_json(result.text)
    chat = db_session.get_one(ChatSession, chat_id)
    chat.current_alternate_model = "Changed__provider__model__mc:72"
    chat.tool_options = ToolOptions()
    db_session.commit()
    assert goal_run_settings(db_session, goal.id) == SETTINGS
