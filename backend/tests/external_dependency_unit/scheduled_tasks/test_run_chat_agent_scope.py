"""What a called or named agent gets in the chat of a scheduled run: the
task's integrations with the task's settings, during the run and after it
(a command that outlives the run never gains the agent's own links), and
an action that the agent's own link blocks stays Blocked."""

from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.agents.models import RunStatus
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.chat import create_chat_session
from onyx.db.enums import (
    LinkValue,
    PluginInstallationPolicy,
    ScheduledTaskRunStatus,
)
from onyx.db.models import ChatMessage, ChatSession, Integration, Persona, User
from onyx.db.persona import upsert_persona
from onyx.db.scheduled_task import sync_chat_run__no_commit
from onyx.integrations.chat_tools import build_integration_chat_tools, chat_apps
from onyx.integrations.models import ActionSettings, ApprovalMode, EffectivePolicy
from onyx.integrations.policy import (
    AgentOfResponse,
    KnownAgent,
    chat_session_integrations,
    resolve_chat_action_policies,
)
from onyx.tools.models import IntegrationChatRequest, IntegrationLinkConfiguration
from onyx.tools.tool_name import model_tool_name
from tests.external_dependency_unit.integration_helpers import (
    give_access,
    link_persona,
    make_mcp_integration,
    stored_action_id,
)
from tests.external_dependency_unit.scheduled_tasks.test_chat_runs import (  # noqa: F401
    _run_with_response,
    _task,
    cleanup,
    owner,
)


def _sales(db_session: Session, owner: User) -> Persona:  # noqa: F811
    return upsert_persona(
        user=owner,
        name=f"Sales {uuid4().hex[:8]}",
        description="Reads orders.",
        starter_messages=None,
        system_prompt="You are Sales.",
        task_prompt=None,
        datetime_aware=None,
        is_public=False,
        tool_ids=[],
        allow_delegation=True,
        db_session=db_session,
    )


def _app(
    db_session: Session,
    owner: User,  # noqa: F811
    cleanup: list[int],  # noqa: F811
    tools: tuple[str, ...],
) -> Integration:
    app, _ = make_mcp_integration(
        db_session,
        server_url=f"https://app-{uuid4().hex[:8]}.example.com/mcp",
        name=f"app-{uuid4().hex[:8]}",
        tools=tools,
    )
    cleanup.append(app.id)
    give_access(
        db_session,
        [app],
        installation_policy=PluginInstallationPolicy.AVAILABLE,
        turned_on_for=[owner.id],
    )
    return app


def _agent_response(
    db_session: Session, response: ChatMessage, agent: Persona, agent_type: str
) -> int:
    """A response of the agent that the run's response called or named, in
    its own chat, as `reserve_child_response__no_commit` saves it."""
    root = db_session.get_one(ChatSession, response.chat_session_id)
    child = ChatSession(
        id=uuid4(),
        spawned_by_message_id=response.id,
        user_id=root.user_id,
        persona_id=agent.id,
        agent_type=agent_type,
        description="",
    )
    db_session.add(child)
    db_session.flush()
    answer = ChatMessage(
        chat_session_id=child.id,
        message="",
        token_count=0,
        message_type=MessageType.ASSISTANT,
        response_status=RunStatus.COMPLETE,
    )
    db_session.add(answer)
    db_session.commit()
    return answer.id


@pytest.mark.parametrize("prefix", ["agent:", "mention:"])
def test_an_agent_in_a_run_chat_gets_the_task_scope_also_after_the_run(
    prefix: str,
    db_session: Session,
    owner: User,  # noqa: F811
    cleanup: list[int],  # noqa: F811
) -> None:
    task_app = _app(db_session, owner, cleanup, ("send_report",))
    own_app = _app(db_session, owner, cleanup, ("list_orders",))
    sales = _sales(db_session, owner)
    link_persona(db_session, sales.id, own_app.id)
    task = _task(
        db_session,
        owner,
        integrations=[
            IntegrationLinkConfiguration(
                integration_id=task_app.id, action_settings=ActionSettings()
            )
        ],
    )
    run, response = _run_with_response(db_session, task, RunStatus.RUNNING)
    run_chat = db_session.get_one(ChatSession, run.chat_session_id)
    sales_response = _agent_response(db_session, response, sales, f"{prefix}{sales.id}")
    normal = create_chat_session(
        db_session, description="mine", user_id=owner.id, persona_id=DEFAULT_PERSONA_ID
    )
    ours = {task_app.id, own_app.id}

    def apps(chat: ChatSession, agent_id: int | None) -> tuple[set, set]:
        got = chat_apps(db_session, owner, chat, agent_id)
        return set(got.loaded) & ours, set(got.connectable) & ours

    def proxy(chat: ChatSession, agent: KnownAgent | AgentOfResponse) -> set:
        held = chat_session_integrations(db_session, owner.id, chat.id, agent)
        assert held is not None
        return set(held) & ours

    # In an ordinary chat, Sales gets its own link.
    assert apps(normal, sales.id) == ({own_app.id}, {own_app.id})
    assert proxy(normal, KnownAgent(sales.id)) == {own_app.id}

    def run_chat_state() -> dict[str, object]:
        return {
            "sales_apps": apps(run_chat, sales.id),
            "sales_proxy": proxy(run_chat, KnownAgent(sales.id)),
            "sales_response": proxy(run_chat, AgentOfResponse(sales_response)),
            "root_apps": apps(run_chat, None),
            "root_proxy": proxy(run_chat, KnownAgent(DEFAULT_PERSONA_ID)),
        }

    task_only = {
        "sales_apps": ({task_app.id}, {task_app.id}),
        "sales_proxy": {task_app.id},
        "sales_response": {task_app.id},
        "root_apps": ({task_app.id}, {task_app.id}),
        "root_proxy": {task_app.id},
    }
    # During the run, Sales gets the task's app, not its own link.
    assert run_chat_state() == task_only

    # After the run ends, a user turn in that chat has the same scope.
    response.response_status = RunStatus.COMPLETE
    db_session.commit()
    sync_chat_run__no_commit(db_session, run)
    db_session.commit()
    assert run.status == ScheduledTaskRunStatus.SUCCEEDED
    assert run_chat_state() == task_only


def test_an_action_that_the_agents_own_link_blocks_stays_blocked_in_a_run_chat(
    db_session: Session,
    owner: User,  # noqa: F811
    cleanup: list[int],  # noqa: F811
) -> None:
    """The task allows both actions. Sales's own link blocks send_report:
    Sales gets no tool for it and the policy blocks it; the chat's own agent
    keeps it."""
    app = _app(db_session, owner, cleanup, ("search", "send_report"))
    send_report = stored_action_id(db_session, app.id, "send_report")
    search = stored_action_id(db_session, app.id, "search")
    allow = ActionSettings(default=LinkValue.ALLOW)
    sales = _sales(db_session, owner)
    own = ActionSettings(actions={send_report: LinkValue.BLOCKED})
    link_persona(db_session, sales.id, app.id, own)
    task = _task(
        db_session,
        owner,
        integrations=[
            IntegrationLinkConfiguration(integration_id=app.id, action_settings=allow)
        ],
    )
    run, _ = _run_with_response(db_session, task, RunStatus.RUNNING)
    chat_id = run.chat_session_id
    assert chat_id is not None

    def tools(persona_id: int, links: ActionSettings | None) -> set[str]:
        request = IntegrationChatRequest(
            persona_id=persona_id,
            integration_links=[]
            if links is None
            else [
                IntegrationLinkConfiguration(
                    integration_id=app.id, action_settings=links
                )
            ],
            approval_mode=ApprovalMode.INTERACTIVE,
            chat_session_id=chat_id,
        )
        return {
            tool.name
            for tool in build_integration_chat_tools(db_session, owner, request)
            if tool.name.startswith(model_tool_name(app.name, ""))
        }

    def policies(agent_id: int) -> dict[int | None, EffectivePolicy]:
        return resolve_chat_action_policies(
            db_session,
            integration=app,
            action_ids=[search, send_report],
            user_id=owner.id,
            chat_session_id=chat_id,
            agent=KnownAgent(agent_id),
        )

    root_tools = tools(DEFAULT_PERSONA_ID, None)
    sales_tools = tools(sales.id, own)
    assert len(root_tools) == 2
    assert len(sales_tools) == 1 and not any("send_report" in t for t in sales_tools)
    assert policies(DEFAULT_PERSONA_ID) == {
        search: EffectivePolicy.ALLOW,
        send_report: EffectivePolicy.ALLOW,
    }
    assert policies(sales.id) == {
        search: EffectivePolicy.ALLOW,
        send_report: EffectivePolicy.BLOCKED,
    }
