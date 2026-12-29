"""Rebuild chat agents and persist file resources needed to resume them."""

import hashlib
from collections.abc import Callable, Sequence
from functools import partial
from io import BytesIO
from uuid import UUID, uuid4

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from onyx.agents.agent_coordination import MAX_CHILD_DEPTH
from onyx.agents.models import AgentState, ExecutionCheckpoint, RunState
from onyx.agents.runtime import Agent
from onyx.chat.agent import (
    ChatFeature,
    build_chat_agent,
    delegated_chat_agent,
    fit_chat_feature,
    owned_subagents,
)
from onyx.chat.checkpoint import CheckpointVersionError
from onyx.chat.connections import ChatConnections
from onyx.chat.delegation import DelegateBuilder, DelegatedAgentUnavailableError
from onyx.chat.models import (
    ChatFeatureState,
    ChatMessageMetadata,
    ChatTurnSetup,
    DelegatedChild,
    SavedAgentContext,
    StagedChatFiles,
)
from onyx.configs.constants import FileOrigin
from onyx.db.chat_response import CHECKPOINT_DUMP_CLEANUP
from onyx.file_store.constants import AGENT_CHECKPOINT_FILE_PREFIX
from onyx.file_store.file_store import get_default_file_store
from onyx.file_store.staging import delete_files_best_effort
from onyx.llm.interfaces import LLM, LLMUserIdentity
from onyx.llm.models import AssistantMessage, Message, ToolResultFields
from onyx.skills.built_in import built_in_agent_definition
from onyx.skills.models import AgentDefinition, ChatSkill
from onyx.skills.naming import mentioned_persona_id
from onyx.tools.file_snapshot import SavedChatFile
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.question.question_tool import QuestionTool
from onyx.tools.tool_implementations.question.shapes import (
    QUESTION_TOOL_NAMES,
    QuestionShape,
)
from onyx.tools.tool_implementations.scheduled_tasks.shapes import (
    SCHEDULE_TOOL_NAMES,
    ScheduleShape,
)
from onyx.tools.tool_implementations.subagents.mention_tools import (
    AskMentionedAgentTool,
    EndTurnTool,
)
from onyx.tools.tool_implementations.subagents.models import ChatConfiguration
from onyx.tools.tool_implementations.subagents.subagent_tools import (
    AgentType,
    ListAgentsTool,
)

_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])


def _shipped_definition(agent_type: str | None) -> AgentDefinition | None:
    """The definition that the code ships now for a saved agent type."""
    return None if agent_type is None else built_in_agent_definition(agent_type)


def _no_delegate(_address: str | None) -> DelegatedChild:
    raise DelegatedAgentUnavailableError("Onyx cannot continue this agent here.")


def restore_subagent(
    history: SavedAgentContext,
    depth: int,
    *,
    setup: ChatTurnSetup,
    llm: LLM,
    tools: list[Tool],
    inject_memories: bool,
    attach_tool_hooks: Callable[[Sequence[Tool]], None] | None = None,
    connections: ChatConnections | None = None,
    delegate: DelegateBuilder = _no_delegate,
) -> Agent:
    """Rebuild a saved child conversation with this request's authorized
    resources, or with its delegated agent's own (`delegate`)."""
    configuration = history.configuration
    if isinstance(configuration, ChatConfiguration):
        owner = history.owner
        definition = _shipped_definition(history.agent_type)
        if history.agent_type not in (None, owner) and definition is None:
            raise ValueError("This agent's type is no longer available")
        if history.sources:
            for message in reversed(history.messages):
                if isinstance(message, AssistantMessage):
                    message.metadata = (
                        message.metadata.model_copy(update={"sources": history.sources})
                        if isinstance(message.metadata, ChatMessageMetadata)
                        else ChatMessageMetadata(sources=history.sources)
                    )
                    break
        state = AgentState(messages=history.messages, checkpoint=history.checkpoint)
        if owner is not None:
            return delegated_chat_agent(
                delegate,
                owner,
                state,
                history.agent_id,
                history.previous_run_id,
                inject_memories=inject_memories,
                depth=depth,
                role=history.agent_type,
            )
        return build_chat_agent(
            state,
            history.agent_id,
            history.previous_run_id,
            setup=setup,
            llm=llm,
            tools=tools,
            inject_memories=inject_memories,
            with_subagents=True,
            is_subagent=True,
            depth=depth,
            attach_tool_hooks=attach_tool_hooks,
            definition=definition,
            connections=connections,
        )[0]
    raise ValueError("This agent's external resources are no longer available")


def restore_chat_agent(
    checkpoint: ExecutionCheckpoint,
    depth: int,
    *,
    llm: LLM,
    tools: list[Tool],
    user_identity: LLMUserIdentity | None,
    subagent_factory: Callable[[int], Callable[[], Agent]],
    agent_types: Callable[[int], Sequence[AgentType]] = lambda _depth: (),
    on_root_drained: Callable[[], None] | None = None,
    on_root_restored: Callable[[ChatFeature], None] | None = None,
    question_tool: Callable[[int, QuestionShape], QuestionTool] | None = None,
    schedule_tools: Callable[[ScheduleShape, str], list[Tool]] | None = None,
    chat_skills: Sequence[ChatSkill] = (),
    use_memories: bool = True,
    attach_tool_hooks: Callable[[Sequence[Tool]], None] | None = None,
    chat_session_id: UUID | None = None,
    connections: ChatConnections | None = None,
    has_unread_agent_result: Callable[[int], bool] | None = None,
    with_subagents: bool = True,
    delegate: DelegateBuilder = _no_delegate,
    delegated_owner: Callable[[str], str | None] = lambda _agent_id: None,
    can_delegate: bool = False,
    mention_tool: AskMentionedAgentTool | None = None,
) -> Agent:
    """Build feature code and resources; Agent.resume restores saved execution state.

    `depth` counts the agent's levels below the root. A chat agent gets the
    agent tools when it had them: every subagent, and a root whose saved step
    declared them. Its children are one level deeper: `subagent_factory(depth)`
    builds them, and `agent_types` gives the typed ones. An agent at `MAX_CHILD_DEPTH` cannot
    start agents. An agent that an agent definition bounds is rebuilt from the
    definition that the code ships now, and its run ends with the message that
    Onyx was updated when the code ships none. A root chat agent gets
    `on_root_drained` as its on_drained hook, and the question tool
    (`question_tool(response_id, shape)`) when its saved step declared one,
    and the scheduled task tools (`schedule_tools(shape, zone)`) when it
    had them, in the saved time zone of the turn.
    `on_root_restored` receives the feature of a restored root before its
    agent is built. `chat_skills`: the user's skills that this turn loaded,
    for the skills catalog. Without `with_subagents`, the agent cannot start
    agents, whatever its saved step declared. An agent that a delegated agent
    owns (`delegated_owner(agent_id)`), that agent or its child, gets the
    owner's model, tools and children from `delegate`.

    The agent gets the tool shapes of `llm`, the model that continues the
    run, as its restored children and sandbox tools do. A saved call of
    another shape's tool ends with the runtime's result for a removed tool.
    """
    snapshot = checkpoint.run_state
    if snapshot.progress is None:
        raise ValueError("Agent restoration requires saved execution progress")
    if snapshot.progress.feature_state is None:
        raise ValueError("Checkpoint has no supported chat feature state")
    try:
        # Only chat state restores. State of any other kind fails here, and
        # the response ends with the message that Onyx was updated.
        state = ChatFeatureState.model_validate(snapshot.progress.feature_state)
    except ValidationError as error:
        raise CheckpointVersionError("Feature state changed shape") from error
    is_root = snapshot.parent_run_id is None
    owner = (
        delegated_owner(snapshot.agent_id)
        if not is_root and snapshot.agent_id is not None
        else None
    )
    definition = _shipped_definition(state.agent_type)
    if state.agent_type not in (None, owner) and definition is None:
        raise CheckpointVersionError("The agent's type is no longer available")
    if owner is not None:
        child = delegate(owner)
        if state.agent_type == owner:
            definition = child.definition
        llm, tools, attach_tool_hooks = child.llm, child.tools, child.attach_tool_hooks
        # The root's connections load the root's integrations; the child's
        # load its agent's.
        connections = child.connections
        owned = partial(
            owned_subagents,
            delegate,
            owner,
            child.setup.agent_definitions,
            inject_memories=use_memories,
        )

        def subagent_factory(depth: int) -> Callable[[], Agent]:
            return owned(depth=depth)[0]

        def agent_types(depth: int) -> Sequence[AgentType]:
            return owned(depth=depth)[1]

    context = checkpoint.agent_state
    # A root whose first step ran the agents that its question named keeps
    # their tool for its waiting calls, and may add nothing to their answers.
    mentions = (
        mention_tool
        if is_root
        and mention_tool is not None
        and any(tool.name == mention_tool.name for tool in snapshot.progress.tools)
        else None
    )
    if mentions is not None:
        tools = [*tools, mentions, EndTurnTool(names_agents=bool(mentions.calls))]
    build = partial(
        ChatFeature,
        is_subagent=not is_root,
        # A named agent streams inside its root's response, which shows its
        # cards.
        shows_command_approvals=is_root
        or (
            owner is not None
            and state.agent_type == owner
            and mentioned_persona_id(owner) is not None
        ),
        messages=context.messages,
        tools=tools,
        code_mode=state.code_mode,
        custom_agent_prompt=state.custom_prompt,
        session_files_prompt=state.session_files_prompt,
        additional_context=state.request_context,
        base_system_prompt=state.base_prompt,
        context_files=state.context_files.restore(),
        persona=state.persona,
        user_memory_context=state.memory,
        llm=llm,
        preferred_tool=state.preferred_tool,
        reasoning_effort=state.reasoning_effort,
        include_citations=state.include_citations,
        all_injected_file_metadata=state.file_metadata,
        # The admin or the user can turn memory off while a response
        # waits: this turn's setting wins over the saved one.
        inject_memories_in_prompt=state.inject_memories and use_memories,
        reminders_enabled=state.reminders_enabled,
        renders_diagrams=state.renders_diagrams,
        files_section=state.files_section,
        create_subagent=subagent_factory(depth + 1)
        if with_subagents
        and (
            depth > 0
            or any(tool.name == ListAgentsTool.name for tool in snapshot.progress.tools)
        )
        else None,
        agent_types=agent_types(depth + 1) if with_subagents else (),
        typed_spawn=is_root and can_delegate,
        definition=definition,
        can_spawn=depth < MAX_CHILD_DEPTH,
        question_tool=partial(question_tool, int(snapshot.run_id))
        if question_tool is not None
        and any(tool.name in QUESTION_TOOL_NAMES for tool in snapshot.progress.tools)
        else None,
        has_unread_agent_result=partial(has_unread_agent_result, int(snapshot.run_id))
        if is_root and has_unread_agent_result is not None
        else None,
        schedule_tools=schedule_tools
        if state.schedule_tools
        or any(tool.name in SCHEDULE_TOOL_NAMES for tool in snapshot.progress.tools)
        else None,
        timezone=state.timezone,
        chat_skills=chat_skills,
        attach_tool_hooks=attach_tool_hooks,
        chat_session_id=chat_session_id,
        connections=connections,
        mention_calls=mentions.calls
        if mentions is not None and mentions.calls
        else None,
    )
    chat = fit_chat_feature(build)
    if is_root and on_root_restored is not None:
        on_root_restored(chat)
    return chat.agent(
        context,
        agent_id=snapshot.agent_id,
        previous_run_id=snapshot.previous_run_id,
        user_identity=user_identity,
        on_drained=on_root_drained if is_root else None,
    )


def persist_checkpoint_files(
    checkpoint: ExecutionCheckpoint, *, session_id: UUID
) -> list[str]:
    """Replace transient file contents with tenant-scoped file-store references,
    and drop the request context, which is never stored.

    Returns the file IDs of the parked programs' dumps that it saved, which
    only this checkpoint holds; a failed save deletes the dumps saved before it."""
    dumps: list[str] = []

    def save(file: SavedChatFile, *, unique: bool = False) -> str:
        """Save under a content ID, or a `unique` one for content that only
        this checkpoint owns; returns the file ID."""
        if file.file_id is not None:
            file.content = None
            return file.file_id
        if file.content is None:
            raise ValueError("Checkpoint file is missing its contents")
        name = uuid4().hex if unique else hashlib.sha256(file.content).hexdigest()
        file_id = f"{AGENT_CHECKPOINT_FILE_PREFIX}{session_id}/{name}"
        store = get_default_file_store()
        if unique or not store.has_file(
            file_id, FileOrigin.OTHER, "application/octet-stream"
        ):
            store.save_file(
                content=BytesIO(file.content),
                display_name=file.filename,
                file_origin=FileOrigin.OTHER,
                file_type="application/octet-stream",
                file_id=file_id,
            )
        file.file_id = file_id
        file.content = None
        return file_id

    def payload(value: BaseModel | None) -> None:
        if isinstance(value, StagedChatFiles):
            for staged in value.staged_files:
                file = SavedChatFile.capture(staged)
                save(file)
                staged.file_id = file.file_id

    def messages(items: list[Message]) -> None:
        for message in items:
            payload(message.metadata)
            if isinstance(message, ToolResultFields):
                payload(message.details)

    def snapshot(record: RunState) -> None:
        messages(record.input_messages)
        messages(record.messages)
        if record.progress is not None:
            progress = record.progress
            if progress.feature_state is not None:
                state = ChatFeatureState.model_validate(progress.feature_state)
                for file in [
                    *state.chat_files,
                    *(file for cell in state.code_cells for file in cell.staged_files),
                ]:
                    save(file)
                dumps.extend(
                    save(cell.program.dump, unique=True) for cell in state.code_cells
                )
                # The request's context is never stored. A run that
                # continues from storage continues without it.
                state.request_context = None
                progress.feature_state = _JSON_OBJECT.validate_python(
                    state.model_dump(mode="json")
                )
            for result in [
                answer.result
                for answer in progress.human_tool_answers.values()
                if answer.result is not None
            ]:
                payload(result.details)
                payload(result.metadata)
        for child in record.child_runs:
            snapshot(child)

    try:
        messages(checkpoint.agent_state.messages)
        snapshot(checkpoint.run_state)
    except BaseException:
        delete_files_best_effort(dumps, CHECKPOINT_DUMP_CLEANUP)
        raise
    return dumps
