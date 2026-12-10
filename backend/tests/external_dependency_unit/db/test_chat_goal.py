from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from onyx.agents.models import ExecutionStatus, RunStatus, StepRecord
from onyx.agents.tools import ToolInvocation
from onyx.chat.goal_models import GoalRunSettings, GoalView
from onyx.chat.models import ResponseRecord
from onyx.configs.constants import MessageType
from onyx.db.chat_goal import control_goal, create_goal, get_goal, report_goal
from onyx.db.chat_inputs import read_chat_inbox
from onyx.db.chat_response import write_response_items
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.goal_dispatch import (
    attach_goal_turn__no_commit,
    charge_goal_compaction__no_commit,
    claim_goal_turn,
    goal_continuation,
    goal_run_settings,
    save_goal_run_settings__no_commit,
)
from onyx.db.models import ChatGoal, ChatGoalTurn, ChatMessage, ChatSession
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import AssistantMessage, ToolResult, Usage
from onyx.llm.override_models import LLMOverride
from onyx.tools.models import ToolContext, ToolOptions
from onyx.tools.tool_implementations.goals import UpdateGoalTool
from tests.external_dependency_unit.conftest import MakeTestUser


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
        create_goal(db_session, chat, sibling, "Reconcile")
    goal = create_goal(db_session, chat, answer, "Reconcile", 1000)
    assert goal == create_goal(db_session, chat, answer, "Reconcile", 1000)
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
            goal = create_goal(db, chat, answer, "Reconcile")
            db.commit()
            return goal

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(create)
        two = pool.submit(create)
        assert one.result(timeout=20) == two.result(timeout=20)


def test_goal_dispatch_rechecks_revision_and_waits_for_input(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat, answer, _ = goal_branch
    db_session.get_one(ChatMessage, answer).response_status = RunStatus.COMPLETE
    goal = create_goal(db_session, chat, answer, "Reconcile")
    inbox = read_chat_inbox(db_session, chat)
    work = goal_continuation(db_session, inbox)
    assert work is not None
    assert work.goal_id == goal.id

    inbox.waiting_response_ids.append(answer)
    assert goal_continuation(db_session, inbox) is None

    paused = control_goal(db_session, chat, answer, goal.id, goal.revision, "pause")
    control_goal(db_session, chat, answer, goal.id, paused.revision, "resume")
    with pytest.raises(OnyxError, match="no longer next"):
        claim_goal_turn(db_session, chat, work)
    next_work = goal_continuation(db_session, read_chat_inbox(db_session, chat))
    assert next_work is not None
    assert next_work.goal_revision != work.goal_revision
    assert claim_goal_turn(db_session, chat, next_work).id == goal.id


def test_goal_budget_ends_automatic_work(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat, answer, _ = goal_branch
    db_session.get_one(ChatMessage, answer).response_status = RunStatus.COMPLETE
    goal = create_goal(db_session, chat, answer, "Reconcile", token_budget=10)
    db_session.get_one(ChatGoal, goal.id).tokens_used = 10
    assert goal_continuation(db_session, read_chat_inbox(db_session, chat)) is None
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
    prior = create_goal(db_session, chat, first, "Compare invoices")
    db_session.commit()
    parent_id = db_session.get_one(ChatMessage, first).parent_message_id
    assert parent_id is not None
    db_session.get_one(ChatMessage, parent_id).latest_child_message_id = sibling
    db_session.commit()
    if recover_first:
        assert goal_continuation(db_session, read_chat_inbox(db_session, chat)) is None
        db_session.commit()
        assert db_session.get_one(ChatGoal, prior.id).status == "paused"
    second = create_goal(db_session, chat, sibling, "Verify purchase orders")
    assert second.id != prior.id
    old = get_goal(db_session, chat, first)
    assert old is not None and old.status == "paused"
    assert old.reason and "branch" in old.reason
    assert get_goal(db_session, chat, sibling) == second


def test_goal_usage_is_charged_once_across_response_saves(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat, answer, _ = goal_branch
    goal = create_goal(db_session, chat, answer, "Reconcile", token_budget=20)
    response = db_session.get_one(ChatMessage, answer)
    record = ResponseRecord(
        run_id=str(answer),
        status=RunStatus.COMPLETE,
        steps=[
            StepRecord(
                input_messages=[],
                message=AssistantMessage(
                    id=f"goal-step-{answer}",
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
    charge_goal_compaction__no_commit(db_session, answer, 7)
    write_response_items(db_session, response, record, {})
    db_session.commit()
    write_response_items(db_session, response, record, {})
    db_session.commit()
    assert db_session.get_one(ChatGoal, goal.id).tokens_used == 17


@pytest.mark.parametrize("research", [False, True])
def test_create_and_resume_require_eligible_selected_response(
    db_session: Session, goal_branch: tuple[UUID, int, int], research: bool
) -> None:
    chat, first, _ = goal_branch
    active = create_goal(db_session, chat, first, "Reconcile invoices")
    paused = control_goal(db_session, chat, first, active.id, active.revision, "pause")
    tip = db_session.get_one(ChatMessage, first)
    tip.is_multi_model_response = not research
    tip.is_deep_research = research
    db_session.flush()
    with pytest.raises(ValueError, match="single-model"):
        create_goal(db_session, chat, first, "Verify sources")
    with pytest.raises(ValueError, match="single-model"):
        control_goal(db_session, chat, first, active.id, paused.revision, "resume")


def test_model_can_pause_only_its_own_current_response(
    db_session: Session, goal_branch: tuple[UUID, int, int]
) -> None:
    chat, answer, sibling = goal_branch
    goal = create_goal(db_session, chat, answer, "Reconcile")
    db_session.commit()
    invocation = ToolInvocation(
        call_id="pause",
        arguments={"status": "paused", "reason": "User requested a pause."},
        cancellation=CancellationSignal(),
        update=lambda _: None,
    )
    stale = UpdateGoalTool(chat, sibling, "UTC").run(invocation, ToolContext())
    assert isinstance(stale, ToolResult) and stale.is_error
    assert "no active goal" in stale.text
    result = UpdateGoalTool(chat, answer, "UTC").run(invocation, ToolContext())
    assert isinstance(result, ToolResult) and not result.is_error
    paused = GoalView.model_validate_json(result.text)
    assert paused.id == goal.id and paused.revision == goal.revision + 1
    assert paused.status == "paused"
    assert goal_continuation(db_session, read_chat_inbox(db_session, chat)) is None


@pytest.mark.parametrize("previously_recorded", [True, False])
def test_goal_run_settings_persist_the_first_available_model_and_tool_scope(
    db_session: Session, goal_branch: tuple[UUID, int, int], previously_recorded: bool
) -> None:
    chat_id, answer, _ = goal_branch
    chat = db_session.get_one(ChatSession, chat_id)
    scoped = GoalRunSettings(
        model=LLMOverride(model_configuration_id=41, temperature=0.3),
        tool_options=ToolOptions(allowed=[]),
    )
    fallback = GoalRunSettings(
        model=LLMOverride(model_configuration_id=72, temperature=1),
        tool_options=ToolOptions(),
    )
    db_session.get_one(ChatMessage, answer).response_status = RunStatus.COMPLETE
    if previously_recorded:
        save_goal_run_settings__no_commit(db_session, answer, scoped)
    goal = create_goal(db_session, chat_id, answer, "Reconcile")
    chat.current_alternate_model = "Changed__provider__model__mc:72"
    chat.tool_options = fallback.tool_options
    response = ChatMessage(
        chat_session_id=chat_id,
        parent_message_id=answer,
        message="",
        token_count=0,
        message_type=MessageType.ASSISTANT,
    )
    db_session.add(response)
    db_session.flush()
    save_goal_run_settings__no_commit(db_session, response.id, fallback)
    attach_goal_turn__no_commit(
        db_session, chat_id, answer, response.id, automatic=True
    )
    db_session.commit()
    assert goal_run_settings(db_session, goal.id) == (
        scoped if previously_recorded else fallback
    )
