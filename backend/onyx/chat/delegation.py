"""Agents that Onyx calls as subagents: the agents that turn on
`allow_delegation`. A child runs with its own agent's prompt, model, tools,
search filter and files, and with the user's document access. Each start and
restore checks the agent again. The agent's files go into the chat's sandbox
in attachments/agents/<agent ID>/ for the rest of the turn."""

import time
from collections.abc import Callable, Sequence
from functools import partial

from sqlalchemy.orm import Session

from onyx.agents.compaction import count_tokens
from onyx.chat.files import (
    build_session_files_prompt,
    determine_search_params,
    extract_context_files,
    resolve_context_user_files,
)
from onyx.chat.incognito import incognito_llm_request_policy
from onyx.chat.models import (
    ChatTurnSetup,
    DelegatedChild,
    DelegatedSetup,
    PersonaPromptConfig,
    ReservedChatResponse,
)
from onyx.chat.prompt_utils import calculate_reserved_tokens, combine_chat_instructions
from onyx.configs.chat_configs import CODE_MODE_ENABLED
from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.engine.sql_engine import (
    get_session_with_current_tenant,
    nested_session_slot,
)
from onyx.db.models import Persona, User
from onyx.db.persona import (
    get_delegated_personas_for_user,
    get_persona_for_chat_turn,
    user_can_access_persona,
)
from onyx.db.tools import capture_persona_tool_configuration
from onyx.db.user_file import capture_user_file_metadata
from onyx.db.user_preferences import fetch_user_preferences
from onyx.file_store.models import SessionFile, SessionFileSource
from onyx.llm.cancellation import current_cancellation
from onyx.llm.factory import get_llm_for_persona, get_llm_token_counter
from onyx.prompts.chat_prompts import (
    DELEGATED_AGENT_FILES_LINE,
    DELEGATED_AGENTS_OMITTED_LINE,
    DELEGATED_AGENTS_PROMPT,
    SUBAGENT_SPAWN_LINE,
)
from onyx.server.features.sandbox.harness_base import (
    chat_file_name,
    delegated_agent_files_dir,
)
from onyx.server.query_and_chat.token_limit import check_model_spend_limits
from onyx.server.usage_limits import check_llm_cost_limit_for_provider
from onyx.skills.models import AgentDefinition
from onyx.skills.naming import (
    DELEGATED_AGENT_PREFIX,
    MENTIONED_AGENT_PREFIX,
    called_persona_id,
    delegated_persona_id,
    mentioned_persona_id,
)
from onyx.tools.models import ToolOptions
from onyx.tools.tool_implementations.sandbox.models import VmChatFile
from onyx.utils.text_processing import shorten
from shared_configs.contextvars import get_current_tenant_id


class DelegatedAgentUnavailableError(ValueError):
    """Its message is written for the user and the model."""


# The control thread renews leases that end after about a minute, and it reads
# Stop. A resume can wait two times.
_CONTROL_THREAD_SLOT_WAIT_S = 2.0
_CALLED_AGENT_UNAVAILABLE = (
    "This agent is not available. It was deleted, Onyx can no longer call it, "
    "or you can no longer use it."
)


# Builds a child of the agent at this address (`agent:<id>`).
DelegateBuilder = Callable[[str | None], DelegatedChild]


# The creator writes the name and the description, so Onyx reads only this
# much of them.
MAX_DELEGATED_NAME_CHARS = 100
MAX_DELEGATED_DESCRIPTION_CHARS = 300
# The reminder goes into each request of an Onyx turn, also when no agent is
# called, so the list of agents fits in this many tokens.
DELEGATED_AGENTS_TOKEN_BUDGET = 2000


def _definition(persona: Persona) -> AgentDefinition:
    name = shorten(persona.name, MAX_DELEGATED_NAME_CHARS, one_line=True)
    return AgentDefinition(
        address=f"{DELEGATED_AGENT_PREFIX}{persona.id}",
        name=f"agent-{persona.id}",
        # A name right after the address made models send "agent:3: Name" as
        # the type.
        description=(
            f"{shorten(persona.description, MAX_DELEGATED_DESCRIPTION_CHARS, one_line=True)}"
            f" (The {name} agent.)"
        ),
        prompt=SUBAGENT_SPAWN_LINE,
    )


def mention_definition(persona: Persona) -> AgentDefinition:
    """The definition of a child that runs `persona` because the user named
    it with `@` (`mention:<id>`)."""
    return AgentDefinition(
        address=f"{MENTIONED_AGENT_PREFIX}{persona.id}",
        name=f"agent-{persona.id}",
        description=shorten(persona.name, MAX_DELEGATED_NAME_CHARS, one_line=True)
        or f"agent-{persona.id}",
        prompt=SUBAGENT_SPAWN_LINE,
    )


def delegated_agents_reminder(definitions: Sequence[AgentDefinition]) -> str | None:
    """The reminder that lists the delegated agents among `definitions`, in
    order, as many as fit in `DELEGATED_AGENTS_TOKEN_BUDGET`. A last line
    counts the agents that do not fit."""
    lines = [
        f"- {definition.address}: {definition.description}"
        for definition in definitions
        if delegated_persona_id(definition.address) is not None
    ]
    if not lines:
        return None
    listed: list[str] = []
    used = count_tokens(DELEGATED_AGENTS_PROMPT.format(agents=""))
    # Room for the line that counts the agents left out.
    reserve = count_tokens(
        "\n" + DELEGATED_AGENTS_OMITTED_LINE.format(count=len(lines))
    )
    for index, line in enumerate(lines):
        cost = count_tokens(("\n" if listed else "") + line)
        is_last = index == len(lines) - 1
        if used + cost + (0 if is_last else reserve) > DELEGATED_AGENTS_TOKEN_BUDGET:
            break
        listed.append(line)
        used += cost
    if len(listed) < len(lines):
        listed.append(
            DELEGATED_AGENTS_OMITTED_LINE.format(count=len(lines) - len(listed))
        )
    return DELEGATED_AGENTS_PROMPT.format(agents="\n".join(listed))


def chat_can_delegate(persona_id: int, project_id: int | None) -> bool:
    """Only an Onyx turn outside a project can delegate. This is fixed for a
    chat, so the spawn tool's schema can depend on it."""
    return persona_id == DEFAULT_PERSONA_ID and project_id is None


def delegated_agent_definitions(
    db_session: Session, user: User, persona_id: int, project_id: int | None
) -> tuple[AgentDefinition, ...]:
    if not chat_can_delegate(persona_id, project_id):
        return ()
    return tuple(
        _definition(persona)
        for persona in get_delegated_personas_for_user(db_session, user)
    )


def check_delegated_access(
    db_session: Session, user: User, address: str | None
) -> None:
    """The message names no agent: the user may no longer see its name. An
    agent that the user named with `@` needs only the user's access; one that
    Onyx calls must also let Onyx call it."""
    mentioned = mentioned_persona_id(address)
    if mentioned is not None:
        if not user_can_access_persona(db_session, mentioned, user):
            raise DelegatedAgentUnavailableError(
                "This agent is not available. It was deleted, or you can no "
                "longer use it."
            )
        return
    persona_id = delegated_persona_id(address)
    if persona_id is None or not get_delegated_personas_for_user(
        db_session, user, persona_id
    ):
        raise DelegatedAgentUnavailableError(_CALLED_AGENT_UNAVAILABLE)


def delegate_slot_wait_check() -> Callable[[], None]:
    """A check for one wait for a session slot, which a Stop of the calling run
    ends. The control thread of a turn, which resumes parked agents, has no run.
    It also renews the leases of the turn, so its wait ends soon, with an error
    that a later control poll retries."""
    signal = current_cancellation()
    if signal is not None:
        return signal.check
    deadline = time.monotonic() + _CONTROL_THREAD_SLOT_WAIT_S

    def check() -> None:
        if time.monotonic() >= deadline:
            raise TimeoutError("No database slot was free for the called agent")

    return check


def delegated_child_setup(
    setup: ChatTurnSetup, user: User, address: str | None
) -> DelegatedSetup:
    """The root's `setup` with the agent's own configuration. The child's file
    list adds the agent's files to the chat's."""
    persona_id = called_persona_id(address)
    if persona_id is None:
        raise DelegatedAgentUnavailableError(_CALLED_AGENT_UNAVAILABLE)
    with (
        nested_session_slot(delegate_slot_wait_check()),
        get_session_with_current_tenant() as db_session,
    ):
        check_delegated_access(db_session, user, address)
        persona = get_persona_for_chat_turn(db_session, persona_id)
        llm = get_llm_for_persona(
            persona=persona,
            user=user,
            user_defaults=fetch_user_preferences(user, db_session).chat_defaults,
            additional_headers=setup.litellm_additional_headers,
            policy_fn=partial(
                incognito_llm_request_policy, setup.incognito_record_mode
            ),
        )
        check_llm_cost_limit_for_provider(
            db_session=db_session,
            tenant_id=get_current_tenant_id(),
            llm_provider_api_key=llm.config.api_key,
            provider=llm.config.model_provider,
            custom_config=llm.config.custom_config,
        )
        check_model_spend_limits(user, llm.config.model_configuration_id)
        agent_files = capture_user_file_metadata(
            resolve_context_user_files(persona, None, user.id, db_session).agent
        )
        tool_configuration = capture_persona_tool_configuration(persona, db_session)
        definition = (
            mention_definition(persona)
            if mentioned_persona_id(address) is not None
            else _definition(persona)
        )
        listed = {file.file_id for file in setup.session_files}
        session_files = [
            *setup.session_files,
            *(
                SessionFile(
                    file_id=str(file.id),
                    filename=file.name,
                    source=SessionFileSource.AGENT,
                )
                for file in agent_files
                if str(file.id) not in listed
            ),
        ]
        files_dir = delegated_agent_files_dir(persona_id)
        session_files_prompt = build_session_files_prompt(
            setup.chat_session_id, session_files
        )
        if session_files_prompt and agent_files and setup.sandbox_tools:
            session_files_prompt += "\n" + DELEGATED_AGENT_FILES_LINE.format(
                directory=files_dir
            )
        prompt = PersonaPromptConfig(
            system_prompt=persona.system_prompt,
            task_prompt=persona.task_prompt,
            datetime_aware=persona.datetime_aware,
            replace_base_system_prompt=persona.replace_base_system_prompt,
        )
        custom_prompt = combine_chat_instructions(
            None, prompt.system_prompt, prompt.replace_base_system_prompt
        )
        # The child's fixed input comes first; its files get the rest.
        reserved_tokens = calculate_reserved_tokens(
            db_session=db_session,
            persona_system_prompt=(
                (prompt.system_prompt or "")
                if prompt.replace_base_system_prompt
                else ""
            )
            + (custom_prompt or "")
            + (session_files_prompt or ""),
            base_system_prompt=setup.base_system_prompt,
            token_counter=get_llm_token_counter(llm),
            tool_family=llm.config.tool_family,
            sandbox_tools=setup.sandbox_tools,
            files_section=setup.files_section,
            browser_target=setup.browser_target,
            user_memory_context=setup.user_memory_context,
        )
    files = extract_context_files(
        user_files=agent_files,
        llm_max_context_window=llm.config.max_input_tokens,
        reserved_token_count=reserved_tokens,
    )
    available_files = setup.available_files
    options = setup.new_msg_req.tool_options
    child_setup = setup.model_copy(
        update={
            # The user's tool picks and search filters for Onyx would
            # replace the agent's own tools and knowledge. The chat's
            # approval mode applies.
            "new_msg_req": setup.new_msg_req.model_copy(
                update={
                    "tool_options": ToolOptions(approval_mode=options.approval_mode)
                }
            )
            if options is not None
            else setup.new_msg_req,
            "persona_id": persona_id,
            "persona": prompt,
            "custom_agent_prompt": custom_prompt,
            "tool_configuration": tool_configuration,
            "responses": [
                ReservedChatResponse(
                    llm=llm,
                    message_id=setup.responses[0].message_id,
                    display_name=llm.config.model_name,
                )
            ],
            "extracted_context_files": files,
            "session_files": session_files,
            "session_files_prompt": session_files_prompt,
            "search_params": determine_search_params(
                persona_id, None, files, code_mode=CODE_MODE_ENABLED
            ),
            "available_files": available_files.model_copy(
                update={
                    "user_file_ids": available_files.user_file_ids
                    + [file.id for file in agent_files]
                }
            ),
        }
    )
    vm_chat_files = [
        VmChatFile(
            file_id=file.file_id,
            path=f"{files_dir}/{chat_file_name(file.file_id, file.name)}",
        )
        for file in agent_files
    ]
    return DelegatedSetup(definition, child_setup, llm, vm_chat_files)
