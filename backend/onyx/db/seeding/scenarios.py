"""Local projects, conversations and private agents. No jobs or model calls."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.chat import create_chat_session__no_commit
from onyx.db.models import (
    ChatInput,
    ChatMessage,
    ChatMessageFeedback,
    ChatSession,
    KVStore,
    Persona,
    Persona__Integration,
    Persona__IntegrationAction,
    Persona__Tool,
    StarterMessage,
    Tool,
    User,
    User__PinnedPersona,
    UserProject,
)
from onyx.db.projects import create_user_project__no_commit
from onyx.db.seeding import chat_history_seeding, environment
from onyx.db.seeding.catalog import (
    can_detach_demo_link,
    first_demo_integration_id,
)
from onyx.db.seeding.models import Example
from onyx.db.seeding.snapshots import snapshot_rows
from onyx.tools.constants import SEARCH_TOOL_ID


class _Scenario(BaseModel):
    project: str
    agent: str
    instructions: str
    chats: list[Example]


_SCENARIOS = (
    _Scenario(
        project="Launch room",
        agent="Launch reviewer",
        instructions="Lead with launch blockers. Name one owner and deadline for each action.",
        chats=[
            Example(
                name="Launch readiness",
                question="Which checks are open for Friday?",
                answer="| Check | Owner | Due |\n|---|---|---|\n| Verify SSO | Priya | Thursday |\n| Review release notes | Max | Friday |",
            ),
            Example(
                name="Release announcement",
                question="Draft our release announcement.",
                answer="You can now share saved searches with your team. Open **Search**, select a saved query, and choose **Share**.",
            ),
        ],
    ),
    _Scenario(
        project="Product research",
        agent="Interview analyst",
        instructions="Separate observations from recommendations. Quantify recurring themes.",
        chats=[
            Example(
                name="Search interviews",
                question="What did we hear about search?",
                answer="Four of six participants repeated a query every morning. Two asked to share results. Test a saved-search shortcut next.",
            ),
            Example(
                name="Study plan",
                question="How should we test the shortcut?",
                answer="1. Ask five new users to save a query.\n2. Have them reopen it tomorrow.\n3. Record time to first result and missed clicks.",
            ),
        ],
    ),
    _Scenario(
        project="Engineering handbook",
        agent="Incident reviewer",
        instructions="Use the deployment timeline. Include reproduction steps and a measurable recovery target.",
        chats=[
            Example(
                name="Outage timeline",
                question="What happened during the deploy?",
                answer="At 09:10 the cache hit rate fell below 40%. At 09:14 the team rolled back. Latency recovered at 09:17.",
            ),
            Example(
                name="Health probe",
                question="How do I verify recovery?",
                answer="Run the probe and check that the response is HTTP 200.\n\n```sh\ncurl -fsS http://localhost:3000/api/health\n```",
            ),
        ],
    ),
    _Scenario(
        project="Ideas inbox",
        agent="Triage assistant",
        instructions="Group incoming ideas by problem, audience and anticipated impact.",
        chats=[],
    ),
)


class _Tracked(BaseModel):
    id: int
    digest: str


class _Project(_Tracked):
    chats: list[UUID] = []
    # None marks a legacy digest that covered the project and all its chats.
    chat_digests: dict[UUID, str] | None = None


class _Agent(_Tracked):
    integration_detached: bool = False


class _State(BaseModel):
    projects: list[_Project] = []
    agents: list[_Agent] = []


def _key(user: User) -> str:
    return f"dev/scenarios/{user.id}"


def _state(db: Session, user: User) -> _State:
    if not environment.LOCAL_SEEDING:
        raise ValueError("Demo scenarios require a local development database")
    record = db.get(KVStore, _key(user))
    return _State.model_validate(record.value) if record else _State()


def _save(db: Session, user: User, state: _State) -> None:
    record = db.get(KVStore, _key(user))
    if not state.projects and not state.agents:
        if record is not None:
            db.delete(record)
    else:
        if record is None:
            record = KVStore(key=_key(user))
            db.add(record)
        record.value = state.model_dump(mode="json")
    db.flush()


def _agent_ids(db: Session, user: User, state: _State) -> list[int]:
    return list(
        db.scalars(
            select(Persona.id)
            .where(
                Persona.user_id == user.id,
                Persona.deleted.is_(False),
                Persona.id.in_([item.id for item in state.agents]),
            )
            .order_by(Persona.id)
        )
    )


def scenario_ids(db: Session, user: User) -> dict[str, list[str]]:
    state = _state(db, user)
    return {
        "projects": [
            str(key)
            for key in db.scalars(
                select(UserProject.id)
                .where(
                    UserProject.user_id == user.id,
                    UserProject.id.in_([item.id for item in state.projects]),
                )
                .order_by(UserProject.id)
            )
        ],
        "agents": [str(key) for key in _agent_ids(db, user, state)],
    }


def scenario_chat_ids(db: Session, user: User) -> list[UUID]:
    return _live_project_chats(db, user, _state(db, user).projects, include_moved=False)


def _live_project_chats(
    db: Session, user: User, projects: list[_Project], *, include_moved: bool
) -> list[UUID]:
    keys = [key for project in projects for key in project.chats]
    if include_moved:
        # A repaired slot retains its earlier chat in the digest map.
        keys.extend(key for project in projects for key in project.chat_digests or {})
        keys = list(dict.fromkeys(keys))
    query = select(ChatSession.id).where(
        ChatSession.id.in_(keys),
        ChatSession.user_id == user.id,
        ChatSession.deleted.is_(False),
    )
    if not include_moved:
        query = query.where(
            ChatSession.project_id.in_([project.id for project in projects])
        )
    active = set(db.scalars(query))
    return [key for key in keys if key in active]


def _digest(db: Session, row: UserProject | Persona) -> str:
    if isinstance(row, Persona):
        return snapshot_rows(
            db,
            [
                (Persona, Persona.id == row.id),
                (Persona__Tool, Persona__Tool.persona_id == row.id),
                (Persona__Integration, Persona__Integration.persona_id == row.id),
                (
                    Persona__IntegrationAction,
                    Persona__IntegrationAction.persona_id == row.id,
                ),
                (User__PinnedPersona, User__PinnedPersona.persona_id == row.id),
            ],
        )
    return snapshot_rows(db, [(UserProject, UserProject.id == row.id)])


def chat_snapshot(db: Session, chat_id: UUID) -> str:
    messages = select(ChatMessage.id).where(ChatMessage.chat_session_id == chat_id)
    return snapshot_rows(
        db,
        [
            (ChatSession, ChatSession.id == chat_id),
            (ChatMessage, ChatMessage.chat_session_id == chat_id),
            (ChatMessageFeedback, ChatMessageFeedback.chat_message_id.in_(messages)),
            (ChatInput, ChatInput.recipient_session_id == chat_id),
        ],
    )


def _unchanged_agent(db: Session, user: User, item: _Agent) -> Persona | None:
    agent = db.get(Persona, item.id, with_for_update=True, populate_existing=True)
    if agent is None or agent.user_id != user.id or _digest(db, agent) != item.digest:
        return None
    if (
        agent.user_files
        or agent.labels
        or agent.groups
        or agent.users
        or agent.document_sets
        or agent.hierarchy_nodes
        or agent.attached_documents
        or db.scalar(select(ChatSession.id).where(ChatSession.persona_id == agent.id))
        is not None
    ):
        return None
    return agent


def apply_scenarios(
    db: Session, user: User, collections: set[str], preset: str
) -> None:
    state = _state(db, user)
    count = 24 if preset == "large" else len(_SCENARIOS)
    now = datetime.now(timezone.utc)
    if "agents" in collections:
        live = set(_agent_ids(db, user, state))
        previous_agents = state.agents
        state.agents = []
        search = db.scalar(select(Tool).where(Tool.in_code_tool_id == SEARCH_TOOL_ID))
        integration = first_demo_integration_id(db, user)
        for i in range(count):
            example = _SCENARIOS[i % len(_SCENARIOS)]
            if i < len(previous_agents) and previous_agents[i].id in live:
                existing = previous_agents[i]
                if (
                    not existing.integration_detached
                    or integration is None
                    or preset == "restricted"
                    or (agent := _unchanged_agent(db, user, existing)) is None
                ):
                    state.agents.append(existing)
                    continue
            else:
                agent = Persona(
                    user_id=user.id,
                    name=example.agent
                    if i < len(_SCENARIOS)
                    else f"{example.agent} {i + 1}",
                    description=example.instructions,
                    system_prompt=example.instructions,
                    starter_messages=[
                        StarterMessage(name=chat.name, message=chat.question)
                        for chat in example.chats
                    ],
                    is_public=False,
                    is_listed=preset != "restricted",
                    tools=[search]
                    if search and i == 1 and preset != "restricted"
                    else [],
                )
                db.add(agent)
                db.flush()
            if i == 0 and integration is not None and preset != "restricted":
                db.add(
                    Persona__Integration(
                        persona_id=agent.id, integration_id=integration
                    )
                )
                db.flush()
            state.agents.append(_Agent(id=agent.id, digest=_digest(db, agent)))
    if "projects" in collections:
        projects = {
            row.id: row
            for row in db.scalars(
                select(UserProject)
                .where(
                    UserProject.user_id == user.id,
                    UserProject.id.in_([item.id for item in state.projects]),
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        }
        previous_projects = state.projects
        state.projects = []
        for i in range(count):
            example = _SCENARIOS[i % len(_SCENARIOS)]
            item = previous_projects[i] if i < len(previous_projects) else None
            project = projects.get(item.id) if item else None
            if item is None or project is None:
                name = (
                    example.project
                    if i < len(_SCENARIOS)
                    else f"{example.project} {i + 1}"
                )
                project = create_user_project__no_commit(name, user.id, db)
                project.instructions = example.instructions
                db.flush()
                item = _Project(
                    id=project.id, digest=_digest(db, project), chat_digests={}
                )
            state.projects.append(item)
            if item.chat_digests is None:
                # A missing or edited row invalidates the whole legacy snapshot.
                if not _project_unchanged(db, project, item):
                    continue
                item.digest = _digest(db, project)
                item.chat_digests = {key: chat_snapshot(db, key) for key in item.chats}
            live_chats = {
                chat.id
                for chat in project.chat_sessions
                if not chat.deleted and chat.user_id == user.id
            }
            previous_chats = item.chats
            item.chats = []
            for j, turn in enumerate(example.chats):
                if j < len(previous_chats) and previous_chats[j] in live_chats:
                    item.chats.append(previous_chats[j])
                    continue
                chat = create_chat_session__no_commit(
                    db, turn.name, user.id, DEFAULT_PERSONA_ID, project_id=project.id
                )
                if preset == "degraded" and j == 1:
                    turn = turn.model_copy(
                        update={"error": "The model timed out.", "answer": ""}
                    )
                chat_history_seeding._write_chat(
                    db, chat, turn, now - timedelta(hours=2 * i + j + 1)
                )
                db.flush()
                item.chats.append(chat.id)
                item.chat_digests[chat.id] = chat_snapshot(db, chat.id)
    _save(db, user, state)


def _project_unchanged(db: Session, project: UserProject, item: _Project) -> bool:
    if any(chat.user_id != project.user_id for chat in project.chat_sessions):
        return False
    digests = item.chat_digests
    if digests is not None:
        return _digest(db, project) == item.digest and all(
            chat.id in digests
            and (chat.deleted or chat_snapshot(db, chat.id) == digests[chat.id])
            for chat in project.chat_sessions
        )
    # Workspaces seeded before per-chat repair used one digest for the whole project.
    sessions = select(ChatSession.id).where(ChatSession.project_id == project.id)
    messages = select(ChatMessage.id).where(ChatMessage.chat_session_id.in_(sessions))
    return item.digest == snapshot_rows(
        db,
        [
            (UserProject, UserProject.id == project.id),
            (ChatSession, ChatSession.project_id == project.id),
            (ChatMessage, ChatMessage.chat_session_id.in_(sessions)),
            (ChatInput, ChatInput.recipient_session_id.in_(sessions)),
            (ChatMessageFeedback, ChatMessageFeedback.chat_message_id.in_(messages)),
        ],
    )


def clear_scenarios(
    db: Session, user: User, collections: set[str]
) -> dict[str, list[str]]:
    state = _state(db, user)
    if "projects" in collections:
        for item in state.projects:
            project = db.get(
                UserProject, item.id, with_for_update=True, populate_existing=True
            )
            if project is None or project.user_id != user.id or project.user_files:
                continue
            if not _project_unchanged(db, project, item):
                continue
            for chat in project.chat_sessions:
                chat.deleted = True
            db.delete(project)
            db.flush()
    clear_agents = "agents" in collections
    if clear_agents or "integrations" in collections:
        for item in state.agents:
            links = list(
                db.scalars(select(Persona__Integration).filter_by(persona_id=item.id))
            )
            if not clear_agents and not links:
                continue
            agent = _unchanged_agent(db, user, item)
            if agent is None:
                continue
            if clear_agents:
                for link in links:
                    db.delete(link)
                agent.deleted = True
            elif len(links) == 1 and can_detach_demo_link(db, user, links[0]):
                db.delete(links[0])
                db.flush()
                # A later agent clear must recognize this intentional change.
                item.digest = _digest(db, agent)
                item.integration_detached = True
    db.flush()
    retained = {}
    if "projects" in collections:
        retained["projects"] = scenario_ids(db, user)["projects"]
        retained["chats"] = [
            str(key)
            for key in _live_project_chats(db, user, state.projects, include_moved=True)
        ]
        state.projects.clear()
    if clear_agents:
        retained["agents"] = [str(key) for key in _agent_ids(db, user, state)]
        state.agents.clear()
    _save(db, user, state)
    return {scope: keys for scope, keys in retained.items() if keys}
