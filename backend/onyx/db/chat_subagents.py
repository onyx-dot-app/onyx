"""Select child sessions and restore their branch-visible conversation context."""

from collections.abc import Callable, Collection
from datetime import datetime
from typing import NamedTuple
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import (
    Integer,
    SQLColumnExpression,
    Text,
    and_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import (
    Session,
    aliased,
    joinedload,
    load_only,
    selectinload,
)
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import CTE

from onyx.agents.execution_records import run_input_message_id
from onyx.agents.models import (
    AgentCompletion,
    AgentInfo,
    RunFailure,
    RunStatus,
    messages_from_steps,
)
from onyx.chat.models import (
    MAX_DISCOVERED_AGENTS,
    ChatBranch,
    ChatMessageMetadata,
    MessageRendering,
    ResponseLink,
    SavedAgentContext,
    SessionAncestor,
    read_message_rendering,
)
from onyx.chat.response import restore_response_sources
from onyx.configs.constants import MessageType, QAFeedbackType
from onyx.context.search.models import SavedSearchDoc
from onyx.db.chat import (
    MAX_AGENT_HISTORY_RUNS,
    agent_path_from_ancestors,
    checkpoint_from_summary,
    feedback_type,
    find_summary_for_ancestry,
    root_response_id,
    session_ancestors,
    translate_db_search_doc_to_saved_search_doc,
    visible_message_ids,
)
from onyx.db.chat_response import (
    read_response_steps,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import (
    ChatMessage,
    ChatMessage__SearchDoc,
    ChatMessageFeedback,
    ChatResponseItem,
    ChatSession,
    ToolCall,
)
from onyx.db.models import (
    SearchDoc as StoredSearchDoc,
)
from onyx.llm.models import Message, UserMessage
from onyx.skills.naming import (
    MENTIONED_AGENT_PREFIX,
    called_persona_id,
)

MAX_AGENT_HISTORY_BYTES = 16 * 1024 * 1024


def load_chat_branch(message_id: int) -> ChatBranch:
    """Read response ancestry after the caller authorizes access."""
    with get_session_with_current_tenant() as db_session:
        message = db_session.get(
            ChatMessage,
            message_id,
            options=[
                load_only(ChatMessage.id, ChatMessage.chat_session_id),
                joinedload(ChatMessage.chat_session).load_only(
                    ChatSession.spawned_by_message_id, ChatSession.deleted
                ),
            ],
        )
        if (
            message is None
            or message.chat_session.spawned_by_message_id is not None
            or message.chat_session.deleted
        ):
            raise ValueError("Chat response is unavailable")
        return ChatBranch(
            chat_session_id=message.chat_session_id,
            message_ids=visible_message_ids(db_session, message),
        )


def visible_agent(
    db_session: Session, branch: ChatBranch, agent_id: str
) -> ChatSession:
    responses = selected_responses(branch)
    agent = db_session.scalar(
        select(ChatSession).where(
            ChatSession.id == UUID(agent_id),
            or_(
                ChatSession.id == branch.chat_session_id,
                ChatSession.spawned_by_message_id.in_(select(responses.c.id)),
            ),
        )
    )
    if agent is None:
        raise ValueError("Agent is unavailable on the selected branch")
    return agent


def selected_responses(branch: ChatBranch) -> CTE:
    """Follow branch-visible invocations without loading response payloads."""
    question = aliased(ChatMessage)
    previous = aliased(ChatMessage)
    responses = (
        select(
            ChatMessage.id,
            ChatMessage.chat_session_id,
            case(
                (previous.response_status.is_not(None), question.parent_message_id),
                else_=None,
            ).label("previous_response_id"),
            ChatMessage.id.label("root_id"),
            ChatMessage.response_status.label("status"),
        )
        .join(question, ChatMessage.parent_message_id == question.id)
        .outerjoin(previous, question.parent_message_id == previous.id)
        .where(
            ChatMessage.id.in_(branch.message_ids),
            ChatMessage.chat_session_id == branch.chat_session_id,
            ChatMessage.response_status.is_not(None),
        )
        .cte("selected_responses", recursive=True)
    )
    # Every child question, including a follow-up, records its invocation.
    # Messages between agents chain runs beyond the spawn depth; each run is
    # newer than the run that started it, so the walk ends.
    invoked = responses.union_all(
        select(
            ChatMessage.id,
            ChatMessage.chat_session_id,
            question.parent_message_id,
            responses.c.root_id,
            ChatMessage.response_status,
        )
        .select_from(responses)
        .join(ToolCall, ToolCall.parent_chat_message_id == responses.c.id)
        .join(question, question.invoking_tool_call_id == ToolCall.id)
        .join(ChatMessage, ChatMessage.parent_message_id == question.id)
        .where(
            ChatMessage.response_status.is_not(None),
            ChatMessage.id > responses.c.id,
        )
    )
    # A run can continue history from another turn than its sender's, so it is
    # visible only when its previous run is visible too.
    connected = (
        select(invoked)
        .where(
            or_(
                invoked.c.chat_session_id == branch.chat_session_id,
                invoked.c.previous_response_id.is_(None),
            )
        )
        .cte("connected_responses", recursive=True)
    )
    return connected.union_all(
        select(invoked)
        .join(connected, invoked.c.previous_response_id == connected.c.id)
        .where(invoked.c.chat_session_id != branch.chat_session_id)
    )


def latest_agent_responses(
    db_session: Session, branch: ChatBranch, agent_ids: Collection[str]
) -> dict[str, ChatMessage]:
    """Each agent's newest branch-visible response with a status."""
    if not agent_ids:
        return {}
    selected = selected_responses(branch)
    rows = db_session.scalars(
        select(ChatMessage)
        .join(selected, ChatMessage.id == selected.c.id)
        .where(
            ChatMessage.chat_session_id.in_([UUID(agent_id) for agent_id in agent_ids]),
        )
        .distinct(ChatMessage.chat_session_id)
        .order_by(ChatMessage.chat_session_id, ChatMessage.id.desc())
        .options(
            load_only(
                ChatMessage.id,
                ChatMessage.chat_session_id,
                ChatMessage.response_status,
                ChatMessage.response_failure,
                ChatMessage.time_sent,
            )
        )
    )
    return {str(row.chat_session_id): row for row in rows}


def latest_agent_response(
    db_session: Session, branch: ChatBranch, agent_id: str
) -> ChatMessage | None:
    return latest_agent_responses(db_session, branch, [agent_id]).get(agent_id)


def read_agent_completions(
    db_session: Session, response_ids: list[int]
) -> list[AgentCompletion]:
    """Read final output of authorized response IDs, without their execution trees."""
    if not response_ids:
        return []
    last_step = (
        select(ChatResponseItem.step_index)
        .where(ChatResponseItem.chat_message_id == ChatMessage.id)
        .order_by(ChatResponseItem.is_answer.desc(), ChatResponseItem.step_index.desc())
        .limit(1)
        .correlate(ChatMessage)
        .scalar_subquery()
    )
    rows = db_session.execute(
        select(ChatMessage, ChatResponseItem)
        .outerjoin(
            ChatResponseItem,
            and_(
                ChatResponseItem.chat_message_id == ChatMessage.id,
                ChatResponseItem.step_index == last_step,
            ),
        )
        .where(ChatMessage.id.in_(response_ids))
        .order_by(ChatMessage.id)
        .options(
            load_only(
                ChatMessage.id,
                ChatMessage.chat_session_id,
                ChatMessage.response_status,
                ChatMessage.response_failure,
            ),
            load_only(ChatResponseItem.message, ChatResponseItem.step_index),
        )
    ).all()
    ancestors = session_ancestors(
        db_session, [response.chat_session_id for response, _ in rows]
    )
    responses = {response.id: response for response, _ in rows}
    # Each step's rendering holds only the citations new to its run, so the
    # output's citations are those of every step up to the output's.
    output_steps = {
        response.id: item.step_index for response, item in rows if item is not None
    }
    renderings = db_session.execute(
        select(
            ChatResponseItem.chat_message_id,
            ChatResponseItem.step_index,
            ChatResponseItem.rendering,
        )
        .where(
            ChatResponseItem.chat_message_id.in_(list(output_steps)),
            ChatResponseItem.rendering.is_not(None),
        )
        .order_by(ChatResponseItem.chat_message_id, ChatResponseItem.step_index)
    ).all()
    sources = _cited_sources(
        db_session,
        [
            (response_id, read_message_rendering(rendering))
            for response_id, step_index, rendering in renderings
            if step_index <= output_steps[response_id]
        ],
        lambda response_id: root_response_id(db_session, responses[response_id]),
    )
    completions: list[AgentCompletion] = []
    for response, item in rows:
        if response.response_status is None or not response.response_status.is_terminal:
            raise ValueError("Agent completion requires a terminal response")
        output = item.message if item is not None else None
        if output is not None and response.id in sources:
            output.metadata = ChatMessageMetadata(sources=sources[response.id])
        completions.append(
            AgentCompletion(
                agent_path=agent_path_from_ancestors(
                    response.chat_session_id, ancestors
                ),
                run_id=str(response.id),
                status=response.response_status,
                output=output,
                failure=response.response_failure,
            )
        )
    return completions


def _cited_sources(
    db_session: Session,
    renderings: list[tuple[int, MessageRendering]],
    root_id: Callable[[int], int],
) -> dict[int, dict[int, SavedSearchDoc]]:
    """Map each response's citation numbers to its cited documents.

    A child response's cited documents can be attached to its root response.
    """
    cited = {
        document_id
        for _, rendering in renderings
        for document_id in rendering.citation_documents.values()
    }
    if not cited:
        return {response_id: {} for response_id, _ in renderings}

    def read(message_ids: set[int]) -> dict[tuple[int, str], SavedSearchDoc]:
        return {
            (
                message_id,
                document.document_id,
            ): translate_db_search_doc_to_saved_search_doc(document)
            for message_id, document in db_session.execute(
                select(ChatMessage__SearchDoc.chat_message_id, StoredSearchDoc)
                .join(
                    StoredSearchDoc,
                    StoredSearchDoc.id == ChatMessage__SearchDoc.search_doc_id,
                )
                .where(
                    ChatMessage__SearchDoc.chat_message_id.in_(message_ids),
                    StoredSearchDoc.document_id.in_(cited),
                )
            )
        }

    documents = read({response_id for response_id, _ in renderings})
    missing = {
        response_id
        for response_id, rendering in renderings
        if any(
            (response_id, document_id) not in documents
            for document_id in rendering.citation_documents.values()
        )
    }
    roots = {response_id: root_id(response_id) for response_id in missing}
    if roots:
        documents.update(read(set(roots.values())))
    sources: dict[int, dict[int, SavedSearchDoc]] = {}
    for response_id, rendering in renderings:
        cited_sources = sources.setdefault(response_id, {})
        for number, document_id in rendering.citation_documents.items():
            document = documents.get((response_id, document_id))
            if document is None and response_id in roots:
                document = documents.get((roots[response_id], document_id))
            if document is None:
                raise ValueError("Cited source is unavailable on the response")
            cited_sources[number] = document
    return sources


def _branch_position(
    branch: ChatBranch, message_id: SQLColumnExpression[int]
) -> ColumnElement[int]:
    """Where the message is on the branch, newest first; NULL when it is not on it."""
    # One array parameter keeps the SQL text the same for every branch length.
    # SQLAlchemy caches each distinct text, with an object for each parameter.
    return func.array_position(
        literal(branch.message_ids, postgresql.ARRAY(Integer)), message_id
    )


def _selected_response_links(
    db_session: Session, branch: ChatBranch, agent_ids: list[UUID]
) -> dict[UUID, list[ResponseLink]]:
    """Read branch-visible response links once, then order each conversation."""
    if not agent_ids:
        return {}
    response_limits = {
        agent_id: len(branch.message_ids)
        if agent_id == branch.chat_session_id
        else MAX_AGENT_HISTORY_RUNS
        for agent_id in agent_ids
    }
    responses = selected_responses(branch)
    rows = (
        db_session.execute(
            select(responses)
            .where(responses.c.chat_session_id.in_(agent_ids))
            .order_by(
                _branch_position(branch, responses.c.root_id),
            )
            .limit(sum(response_limits.values()) + 1)
        )
        .mappings()
        .all()
    )
    links_by_agent: dict[UUID, list[ResponseLink]] = {
        agent_id: [] for agent_id in agent_ids
    }
    for link in TypeAdapter(list[ResponseLink]).validate_python(rows):
        links = links_by_agent[link.chat_session_id]
        links.append(link)
        if len(links) > response_limits[link.chat_session_id]:
            raise ValueError("Selected agent history exceeds its response limit")
    return {
        agent_id: links
        if agent_id == branch.chat_session_id
        else _order_response_links(links)
        for agent_id, links in links_by_agent.items()
    }


def _order_response_links(links: list[ResponseLink]) -> list[ResponseLink]:
    """Follow predecessors from the unique selected tip, newest response first."""
    if not links:
        return []
    predecessors = {link.previous_response_id for link in links}
    tips = [link for link in links if link.id not in predecessors]
    if len(tips) != 1:
        raise ValueError("Child history has ambiguous response selection")
    by_id = {link.id: link for link in links}
    selected: list[ResponseLink] = []
    visited: set[int] = set()
    current = tips[0]
    while True:
        if current.id in visited:
            raise ValueError("Agent history contains a cycle")
        visited.add(current.id)
        selected.append(current)
        if current.previous_response_id is None:
            break
        predecessor = by_id.get(current.previous_response_id)
        if predecessor is None:
            raise ValueError("Child history crosses the selected branch")
        current = predecessor
    if len(selected) != len(links):
        raise ValueError("Child history contains disconnected responses")
    return selected


def _check_history_size(db_session: Session, response_ids: list[int]) -> None:
    item_bytes = (
        select(
            func.coalesce(
                func.sum(
                    func.coalesce(
                        func.octet_length(cast(ChatResponseItem.message, Text)), 0
                    )
                    + func.coalesce(
                        func.octet_length(cast(ChatResponseItem.rendering, Text)), 0
                    )
                    + func.octet_length(cast(ChatResponseItem.inputs, Text))
                ),
                0,
            )
        )
        .where(ChatResponseItem.chat_message_id.in_(response_ids))
        .scalar_subquery()
    )
    tool_bytes = (
        select(
            func.coalesce(
                func.sum(
                    func.coalesce(func.octet_length(cast(ToolCall.result, Text)), 0)
                    + func.coalesce(
                        func.octet_length(cast(ToolCall.tool_call_arguments, Text)), 0
                    )
                ),
                0,
            )
        )
        .where(ToolCall.parent_chat_message_id.in_(response_ids))
        .scalar_subquery()
    )
    question = aliased(ChatMessage)
    input_bytes = (
        select(func.coalesce(func.sum(func.octet_length(question.message)), 0))
        .select_from(ChatMessage)
        .join(question, ChatMessage.parent_message_id == question.id)
        .where(ChatMessage.id.in_(response_ids))
        .scalar_subquery()
    )
    total_bytes = db_session.execute(
        select(item_bytes + tool_bytes + input_bytes)
    ).scalar_one()
    if total_bytes > MAX_AGENT_HISTORY_BYTES:
        raise ValueError("Agent history exceeds its content limit")


def _load_history(
    db_session: Session,
    branch: ChatBranch,
    agent: ChatSession,
    before_response_id: int | None = None,
) -> SavedAgentContext:
    links = [
        link
        for link in _selected_response_links(db_session, branch, [agent.id])[agent.id]
        if before_response_id is None or link.id < before_response_id
    ]
    by_id = {link.id: link for link in links}
    response_ids = [link.id for link in links]
    _check_history_size(db_session, response_ids)
    rows = {
        row.id: row
        for row in db_session.scalars(
            select(ChatMessage)
            .where(ChatMessage.id.in_(response_ids))
            .options(
                joinedload(ChatMessage.parent_message),
                selectinload(ChatMessage.response_items),
                selectinload(ChatMessage.tool_calls),
            )
        )
    }
    responses = [rows[link.id] for link in links]
    messages: list[Message] = []
    for response in reversed(responses):
        question = response.parent_message
        if question is None or question.chat_session_id != response.chat_session_id:
            raise ValueError("Response has no question in its conversation")
        if question.message_type == MessageType.USER:
            messages.append(
                UserMessage(
                    id=(
                        run_input_message_id(str(response.id), 0)
                        if question.invoking_tool_call_id is not None
                        else f"chat:{question.id}"
                    ),
                    content=question.message,
                )
            )
        elif question.message_type != MessageType.AGENT_RESULTS:
            raise ValueError("Response question is not a user or results message")
        response_messages = messages_from_steps(read_response_steps(response))
        restore_response_sources(
            response_messages,
            {},
            {
                item.id: read_message_rendering(item.rendering)
                for item in response.response_items
                if item.rendering is not None
            },
        )
        messages.extend(response_messages)
    restored = SavedAgentContext(
        agent_id=str(agent.id),
        configuration=agent.restoration_config,
        agent_type=agent.agent_type,
        owner=delegated_owners(db_session, [agent.id]).get(agent.id),
        messages=messages,
        previous_run_id=str(responses[0].id) if responses else None,
    )
    if responses:
        summary = find_summary_for_ancestry(
            db_session, agent.id, visible_message_ids(db_session, responses[0])
        )
        restored.checkpoint = checkpoint_from_summary(summary)
    for sources in _cited_sources(
        db_session,
        [
            (response.id, read_message_rendering(item.rendering))
            for response in reversed(responses)
            for item in response.response_items
            if item.rendering
        ],
        lambda response_id: by_id[response_id].root_id,
    ).values():
        restored.sources.update(sources)
    return restored


def load_agent_history(
    branch: ChatBranch, agent_id: str, *, before_response_id: int | None = None
) -> SavedAgentContext:
    """The agent's saved conversation, or only its runs before
    `before_response_id`."""
    with get_session_with_current_tenant() as db_session:
        return _load_history(
            db_session,
            branch,
            visible_agent(db_session, branch, agent_id),
            before_response_id,
        )


def agent_metadata(
    agent: ChatSession,
    ancestors: dict[UUID, SessionAncestor],
    latest_response_id: int | None,
    status: RunStatus | None,
    failure: RunFailure | None = None,
    current_turn: bool = False,
    started_at: datetime | None = None,
) -> AgentInfo:
    parent_id = ancestors[agent.id].parent_id
    return AgentInfo(
        id=str(agent.id),
        path=agent_path_from_ancestors(agent.id, ancestors),
        parent_id=str(parent_id) if parent_id else None,
        description=agent.description or "" if parent_id else "",
        restoration_config=agent.restoration_config,
        agent_type=agent.agent_type,
        latest_run_id=str(latest_response_id)
        if latest_response_id is not None
        else None,
        latest_run_started_at=started_at,
        status=status,
        failure_kind=failure.kind if failure is not None else None,
        current_turn=current_turn,
    )


def selected_agent_message_ids(
    db_session: Session, branch: ChatBranch, agent_id: UUID
) -> set[int]:
    """The agent's branch-visible responses and the questions they answer."""
    responses = selected_responses(branch)
    rows = db_session.execute(
        select(ChatMessage.id, ChatMessage.parent_message_id)
        .join(responses, ChatMessage.id == responses.c.id)
        .where(ChatMessage.chat_session_id == agent_id)
    ).all()
    ids = {row.id for row in rows}
    ids.update(row.parent_message_id for row in rows if row.parent_message_id)
    return ids


def agent_run_summaries(
    db_session: Session, run_ids: Collection[int]
) -> dict[int, tuple[str | None, float | None]]:
    """Each run's model name and saved processing time, by response id."""
    if not run_ids:
        return {}
    rows = db_session.execute(
        select(
            ChatMessage.id,
            ChatMessage.model_display_name,
            ChatMessage.processing_duration_seconds,
        ).where(ChatMessage.id.in_(run_ids))
    ).all()
    return {
        row.id: (row.model_display_name, row.processing_duration_seconds)
        for row in rows
    }


def latest_feedback_by_response(
    db_session: Session, response_ids: Collection[int]
) -> dict[int, QAFeedbackType]:
    """The user's latest vote on each response; a response with no vote is
    missing."""
    if not response_ids:
        return {}
    rows = db_session.execute(
        select(ChatMessageFeedback.chat_message_id, ChatMessageFeedback.is_positive)
        .where(ChatMessageFeedback.chat_message_id.in_(response_ids))
        .order_by(ChatMessageFeedback.id)
    ).all()
    votes: dict[int, QAFeedbackType] = {}
    for response_id, is_positive in rows:
        if response_id is None:
            continue
        if is_positive is None:
            votes.pop(response_id, None)
        else:
            votes[response_id] = feedback_type(is_positive)
    return votes


def first_response_ids(
    db_session: Session, session_ids: Collection[UUID]
) -> dict[UUID, int]:
    """The first response of each session that has one."""
    if not session_ids:
        return {}
    rows = db_session.execute(
        select(ChatMessage.chat_session_id, func.min(ChatMessage.id))
        .where(
            ChatMessage.chat_session_id.in_(session_ids),
            ChatMessage.message_type == MessageType.ASSISTANT,
        )
        .group_by(ChatMessage.chat_session_id)
    ).all()
    return {row[0]: row[1] for row in rows}


class NamedAgentText(NamedTuple):
    """What an agent that a root response named wrote, and how its latest
    run ended."""

    texts: list[str]
    status: RunStatus | None
    failure: RunFailure | None


def named_agent_texts(
    db_session: Session, response_id: int
) -> dict[int, NamedAgentText]:
    """The non-blank texts of the saved steps of the answer of each agent that
    a root response named with `@` (the first response of its `mention:` child
    chat), by agent, in order, with how that response ended. A stopped step
    keeps the text that the agent wrote."""
    first = aliased(ChatMessage)
    first_response = (
        select(func.min(first.id))
        .where(
            first.chat_session_id == ChatSession.id,
            first.message_type == MessageType.ASSISTANT,
        )
        .correlate(ChatSession)
        .scalar_subquery()
    )
    rows = db_session.execute(
        select(
            ChatSession.persona_id,
            ChatMessage.response_status,
            ChatMessage.response_failure,
            ChatResponseItem.message,
        )
        .join(ChatMessage, ChatMessage.chat_session_id == ChatSession.id)
        .join(ChatResponseItem, ChatResponseItem.chat_message_id == ChatMessage.id)
        .where(
            ChatSession.spawned_by_message_id == response_id,
            ChatSession.agent_type.startswith(MENTIONED_AGENT_PREFIX),
            # The response of the call that named the agent, which a
            # resumption continues; a later message to the agent is another.
            ChatMessage.id == first_response,
        )
        .order_by(ChatResponseItem.step_index)
    ).all()
    agents: dict[int, NamedAgentText] = {}
    for persona_id, status, failure, message in rows:
        if persona_id is None:
            continue
        agent = agents.setdefault(persona_id, NamedAgentText([], None, None))
        if text := message.text.strip():
            agent.texts.append(text)
        agents[persona_id] = agent._replace(status=status, failure=failure)
    return agents


def delegated_owners(
    db_session: Session, agent_ids: Collection[UUID]
) -> dict[UUID, str]:
    """The called agent (`agent:<id>` or `mention:<id>`) whose resources
    each agent uses: its own type, or its parent's. Only a root calls an
    agent, and a called agent's child is at MAX_CHILD_DEPTH, so no other
    ancestor can be one."""
    spawner = aliased(ChatMessage)
    parent = aliased(ChatSession)
    rows = db_session.execute(
        select(ChatSession.id, ChatSession.agent_type, parent.agent_type)
        .outerjoin(spawner, spawner.id == ChatSession.spawned_by_message_id)
        .outerjoin(parent, parent.id == spawner.chat_session_id)
        .where(ChatSession.id.in_(agent_ids))
    )
    owners: dict[UUID, str] = {}
    for agent_id, own, parents in rows.tuples():
        owner = own if called_persona_id(own) is not None else parents
        if owner is not None and called_persona_id(owner) is not None:
            owners[agent_id] = owner
    return owners


def unfinished_called_persona_ids(
    db_session: Session, chat_session_id: UUID
) -> set[int]:
    """The agents that Onyx called or the user named in the chat whose run
    has not finished: running, or suspended until an answer resumes it."""
    spawner = aliased(ChatMessage)
    agent_types = db_session.scalars(
        select(ChatSession.agent_type)
        .join(spawner, spawner.id == ChatSession.spawned_by_message_id)
        .join(ChatMessage, ChatMessage.chat_session_id == ChatSession.id)
        .where(
            spawner.chat_session_id == chat_session_id,
            ChatMessage.response_status.in_([RunStatus.RUNNING, RunStatus.SUSPENDED]),
        )
        .distinct()
    )
    return {
        persona_id
        for agent_type in agent_types
        if (persona_id := called_persona_id(agent_type)) is not None
    }


def load_session_agent_metadata(
    message_id: int, *, branch: ChatBranch | None = None, include_root: bool = True
) -> list[AgentInfo]:
    """Read the agent tree visible on a branch: agents that visible responses spawned."""
    branch = branch if branch is not None else load_chat_branch(message_id)
    with get_session_with_current_tenant() as db_session:
        responses = selected_responses(branch)
        agents = list(
            db_session.scalars(
                select(ChatSession)
                .where(
                    or_(
                        (ChatSession.id == branch.chat_session_id)
                        if include_root
                        else False,
                        ChatSession.spawned_by_message_id.in_(select(responses.c.id)),
                    )
                )
                .order_by(
                    ChatSession.spawned_by_message_id.desc().nullsfirst(),
                    ChatSession.id,
                )
                .limit(MAX_DISCOVERED_AGENTS)
            )
        )
        if not agents:
            return []
        agent_ids = [agent.id for agent in agents]
        ancestors = (
            session_ancestors(db_session, agent_ids)
            if any(agent.spawned_by_message_id is not None for agent in agents)
            else {
                agent.id: SessionAncestor(
                    id=agent.id, agent_name=agent.agent_name, parent_id=None
                )
                for agent in agents
            }
        )
        latest_by_agent = latest_agent_responses(
            db_session,
            branch,
            [str(agent.id) for agent in agents if agent.id != branch.chat_session_id],
        )
        # Runs reserved after the user's latest message belong to the current turn.
        latest_user_message = (
            db_session.scalar(
                select(func.max(ChatMessage.id)).where(
                    ChatMessage.id.in_(branch.message_ids),
                    ChatMessage.message_type == MessageType.USER,
                )
            )
            if latest_by_agent
            else None
        )
        metadata: list[AgentInfo] = []
        for agent in agents:
            if agent.id == branch.chat_session_id:
                # Root discovery needs only the latest response, not its full history.
                latest_root = db_session.execute(
                    select(ChatMessage.id, ChatMessage.response_status)
                    .where(
                        ChatMessage.chat_session_id == branch.chat_session_id,
                        ChatMessage.id.in_(branch.message_ids),
                        ChatMessage.response_status.is_not(None),
                    )
                    .order_by(_branch_position(branch, ChatMessage.id))
                    .limit(1)
                ).one_or_none()
                latest_id, status = (
                    latest_root if latest_root is not None else (None, None)
                )
                failure = None
                started_at = None
            else:
                latest = latest_by_agent.get(str(agent.id))
                latest_id = latest.id if latest else None
                status = latest.response_status if latest else None
                failure = latest.response_failure if latest else None
                started_at = latest.time_sent if latest else None
            metadata.append(
                agent_metadata(
                    agent,
                    ancestors,
                    latest_id,
                    status,
                    failure,
                    current_turn=agent.id == branch.chat_session_id
                    or (
                        latest_id is not None
                        and latest_user_message is not None
                        and latest_id > latest_user_message
                    ),
                    started_at=started_at,
                )
            )
        return metadata


def lookup_session_agent(
    branch: ChatBranch, agent_id: str, parent_agent_id: str
) -> AgentInfo | None:
    with get_session_with_current_tenant() as db_session:
        parent = visible_agent(db_session, branch, parent_agent_id)
        responses = selected_responses(branch)
        agent = db_session.scalar(
            select(ChatSession).where(
                ChatSession.id == UUID(agent_id),
                ChatSession.spawned_by_message_id.in_(select(responses.c.id)),
            )
        )
        if agent is None:
            return None
        ancestors = session_ancestors(db_session, [agent.id])
        if ancestors[agent.id].parent_id != parent.id:
            return None
        latest = latest_agent_response(db_session, branch, agent_id)
        return agent_metadata(
            agent,
            ancestors,
            latest.id if latest else None,
            latest.response_status if latest else None,
            latest.response_failure if latest else None,
        )


def spawning_question(
    db_session: Session, child_session_id: UUID
) -> tuple[UUID, int] | None:
    """The root chat and the question whose response started the child
    session, or None when it is gone or is the chat's first message."""
    child = db_session.get(ChatSession, child_session_id)
    spawner = (
        db_session.get(ChatMessage, child.spawned_by_message_id)
        if child is not None and child.spawned_by_message_id is not None
        else None
    )
    question = spawner.parent_message if spawner is not None else None
    if question is None or question.parent_message_id is None:
        return None
    return question.chat_session_id, question.id
