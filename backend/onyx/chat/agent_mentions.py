"""The agents that a message names with `@`. Each runs
as a foreground subagent of the turn's root response (`mention:<id>`), and
the chat's agent stays the one that answers."""

import re
from collections.abc import Callable, Collection, Mapping, Sequence

from sqlalchemy.orm import Session

from onyx.agents.compaction import is_input_context
from onyx.agents.models import RunFailure, RunFailureKind, RunStatus
from onyx.chat.citation_processor import markdown_code_at, text_without_citations
from onyx.chat.mention_models import (
    MAX_AGENT_MENTIONS,
    AgentMention,
    Mention,
    RecordedAgentMention,
    RecordedMention,
)
from onyx.chat.models import ChatHistoryResult, ChatResponseSnapshot, PromptMetadata
from onyx.db.api_key import ApiKeyChatScope
from onyx.db.chat_subagents import named_agent_texts
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ChatSession, User
from onyx.db.persona import get_persona_names, user_can_access_persona
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.llm.models import (
    AssistantMessage,
    Message,
    TextContent,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from onyx.prompts.chat_prompts import (
    MENTION_ANSWERED_MARK,
    MENTION_IMAGES_NOTE,
    MENTION_ONLY_FIRST_TASK,
    MENTION_ONLY_TASK,
    MENTION_STOPPED_NOTE,
    OTHER_AGENT_ANSWER_LABEL,
)
from onyx.tools.constants import ASK_MENTIONED_AGENT_TOOL_NAME, END_TURN_TOOL_NAME
from onyx.tools.tool_implementations.subagents.mention_tools import (
    is_scripted_mention_call,
    mention_input_text,
    prompt_name,
    scripted_mention_agent_id,
)
from onyx.tools.tool_implementations.subagents.models import MentionAnswerDetails


def mentioned_agent_ids(
    mentions: Sequence[Mention | RecordedMention],
) -> list[int]:
    """The agents that `mentions` name, once each, in order."""
    return list(
        dict.fromkeys(m.persona_id for m in mentions if isinstance(m, AgentMention))
    )


def resolve_agent_mentions(
    db_session: Session,
    user: User,
    chat_session: ChatSession,
    mentions: Sequence[Mention | RecordedMention],
    key_scope: ApiKeyChatScope | None = None,
) -> list[RecordedAgentMention]:
    """The records of the agents that `mentions` name, after the checks that
    a turn makes before it starts them. The chat's own agent already answers,
    so a mention of it starts nothing."""
    agent_ids = [
        agent_id
        for agent_id in mentioned_agent_ids(mentions)
        if agent_id != chat_session.persona_id
    ]
    if not agent_ids:
        return []
    if len(agent_ids) > MAX_AGENT_MENTIONS:
        raise OnyxError(
            OnyxErrorCode.TOO_MANY_AGENT_MENTIONS,
            f"Name at most {MAX_AGENT_MENTIONS} agents in one message",
        )
    if chat_session.project_id is not None:
        raise OnyxError(OnyxErrorCode.AGENT_IN_PROJECT_CHAT, "No agents in projects")
    if chat_session.incognito_record_mode is not None:
        raise OnyxError(
            OnyxErrorCode.AGENT_IN_INCOGNITO_CHAT, "No agents in incognito chats"
        )
    names = get_persona_names(db_session, agent_ids)
    # A saved question keeps the name that its text shows, also after the
    # agent is renamed; a new question takes the agent's name.
    shown = {
        mention.persona_id: mention.name
        for mention in mentions
        if isinstance(mention, RecordedAgentMention)
    }
    records: list[RecordedAgentMention] = []
    for agent_id in agent_ids:
        if agent_id not in names or not user_can_access_persona(
            db_session, agent_id, user
        ):
            raise OnyxError(
                OnyxErrorCode.AGENT_ACCESS_DENIED, "No access to this agent"
            )
        if key_scope is not None:
            key_scope.check_persona(agent_id)
        records.append(
            RecordedAgentMention(
                persona_id=agent_id, name=shown.get(agent_id, names[agent_id])
            )
        )
    return records


def question_attachments(
    history: ChatHistoryResult, *, skill_message_count: int
) -> list[Message]:
    """The question's attachments, as the root reads them, for a named agent:
    its file messages, then one message with its images. The question's text
    is not here: the child's own first message is its task. The root's skill
    messages are left out."""
    question_messages = history.messages[history.input_start :]
    *files, question = question_messages[: len(question_messages) - skill_message_count]
    if not isinstance(question, UserMessage):
        raise ValueError("The question's last message is not the user's.")
    metadata = question.metadata
    images = metadata.image_files if isinstance(metadata, PromptMetadata) else None
    if not images:
        return files
    image_tokens = sum(image.token_count for image in images)
    return [
        *files,
        UserMessage(
            content=MENTION_IMAGES_NOTE,
            metadata=PromptMetadata(
                token_count=image_tokens,
                image_files=images,
                image_token_count=image_tokens,
            ),
        ),
    ]


def mention_task_text(
    question: str,
    mentions: Sequence[RecordedAgentMention],
    *,
    starts_chat: bool = False,
) -> str:
    """The first message of each named agent: the question, or the fixed
    task when the question is only the agents' `@` names. In a chat's first
    message there is no conversation to answer, so the agent greets."""
    rest = question
    # A longer name first, so a shorter one cannot take part of it.
    for mention in sorted(mentions, key=lambda m: len(m.name), reverse=True):
        rest = rest.replace(f"@{mention.name}", "")
    if rest.strip():
        return question
    return MENTION_ONLY_FIRST_TASK if starts_chat else MENTION_ONLY_TASK


def other_agent_label(
    message_id: str, name: str, token_counter: Callable[[str], int]
) -> UserMessage:
    """The label before an answer of an agent that is not the turn's agent."""
    label = OTHER_AGENT_ANSWER_LABEL.format(name=prompt_name(name))
    return UserMessage(
        id=message_id,
        content=label,
        metadata=PromptMetadata(
            token_count=token_counter(label),
            is_input_context=True,
            labels_next=True,
        ),
    )


def expand_mention_answers(
    messages: list[Message],
    *,
    stopped_calls: Sequence[Message] = (),
    quiet_ids: Collection[str] = (),
    response_id: int,
    turn_agent_id: int | None,
    names: Mapping[int, str],
    token_counter: Callable[[str], int],
) -> tuple[list[Message], list[Message]]:
    """A saved root response's messages for history (`quiet_ids`: its steps
    that ended quietly): the answers of the
    agents that its question named, then the root's own messages. Each
    answer becomes an answer of its agent, as a past answer is: the turn's
    agent reads its own as its own, and another agent's after a label with
    that agent's name. The scripted call and its results leave.
    `stopped_calls` are the saved messages before incomplete calls leave: a
    stop leaves a named agent's call with no result, and its answer is then
    what the agent wrote, from its own chat."""
    calls = {
        call.id: agent_id
        for message in [*messages, *stopped_calls]
        if isinstance(message, AssistantMessage)
        for call in message.tool_calls
        if (agent_id := scripted_mention_agent_id(call.name, call.id, call.arguments))
        is not None
    }
    results: dict[str, ToolResultMessage] = {}
    hidden: set[str] = set()
    rest: list[Message] = []
    for message in messages:
        if _is_scripted_step(message):
            continue
        # A step that only ends the turn or calls the mention tool itself,
        # which the server refused, shows nowhere: the user never saw its
        # text, so history leaves it out with its results.
        if (
            isinstance(message, AssistantMessage)
            and message.tool_calls
            and all(_is_hidden_root_call(call) for call in message.tool_calls)
            and (not message.text or message.id in quiet_ids)
        ):
            hidden.update(call.id for call in message.tool_calls)
            continue
        if isinstance(message, ToolResultMessage) and message.tool_call_id in hidden:
            continue
        if isinstance(message, ToolResultMessage) and message.tool_call_id in calls:
            results[message.tool_call_id] = message
            continue
        rest.append(message)

    stopped: dict[int, str] | None = None
    answers: list[Message] = []
    for call_id in dict.fromkeys([*results, *calls]):
        agent_id = calls[call_id]
        result = results.get(call_id)
        answer = result.content if result else ""
        if not answer.strip():
            # A stop leaves the call with no result; the agent's own chat
            # keeps what it wrote.
            if stopped is None:
                stopped = partial_mention_answers(response_id)
            answer = stopped.get(agent_id, "")
        # The answer's citation numbers are its own run's; the root's history
        # would read them as its own.
        answer = text_without_citations(answer)
        if agent_id != turn_agent_id:
            answers.append(
                other_agent_label(
                    f"chat:{response_id}:mention:{agent_id}:agent",
                    names.get(agent_id, "another agent"),
                    token_counter,
                )
            )
        # The answer keeps its result's ID, so a compaction checkpoint that
        # ends at the last result still finds its cutoff.
        answers.append(
            AssistantMessage(
                id=result.id if result else f"chat:{response_id}:mention:{agent_id}",
                content=[TextContent(text=answer)],
                metadata=PromptMetadata(token_count=token_counter(answer)),
            )
        )
    # A root that added nothing to its agents' answers leaves no answer.
    if answers and not any(
        isinstance(message, AssistantMessage) and (message.text or message.tool_calls)
        for message in rest
    ):
        rest = []
    return answers, rest


def _is_scripted_step(message: Message) -> bool:
    return (
        isinstance(message, AssistantMessage)
        and bool(message.tool_calls)
        and all(
            is_scripted_mention_call(call.name, call.id) for call in message.tool_calls
        )
    )


def _is_hidden_root_call(call: ToolCall) -> bool:
    """end_turn, or a model's call of the mention tool, which the server
    refuses."""
    return call.name == END_TURN_TOOL_NAME or (
        call.name == ASK_MENTIONED_AGENT_TOOL_NAME
        and not is_scripted_mention_call(call.name, call.id)
    )


def _marked_mentions(text: str, names: Collection[str]) -> str:
    """`text` with each `@Name` of `names` as the note that the agent already
    answered: a whole mention only, and not in code. The `@` of a mention
    starts the text or a line, or follows white space or an opening bracket
    or quote, as the composer writes a tile; no word character follows the
    name. An address such as `ops+@Reviewer.com` and code keep their text."""
    if not names:
        return text
    # A longer name first, so a shorter one cannot take part of it.
    mention = re.compile(
        r"(?:^|(?<=[\s([{\"'\u201c\u2018]))@("
        + "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
        + r")(?!\w)",
        re.MULTILINE,
    )
    in_code = markdown_code_at(text)
    return mention.sub(
        lambda match: (
            match.group(0)
            if in_code(match.start())
            else MENTION_ANSWERED_MARK.format(name=prompt_name(match.group(1)))
        ),
        text,
    )


def mention_results_as_input(
    messages: Sequence[Message], *, token_counter: Callable[[str], int]
) -> list[Message]:
    """The root's messages as its model reads them in the turn of its named
    agents: the scripted call leaves, each result, its note and the agent's
    answer, is a user message, and in the question each `@` name of an agent
    that answered says so. Code mode calls tools only from programs, so a
    direct call in the model's history leads it to call program functions
    directly; a raw `@` name reads to a small model as an order to contact
    that agent. The saved messages do not change."""
    calls: set[str] = set()
    assembled: list[Message] = []
    question_index: int | None = None
    answered: list[str] = []
    for message in messages:
        if isinstance(message, AssistantMessage) and _is_scripted_step(message):
            if not calls:
                # The question: the last user message that is not context,
                # such as a picked skill's or integration's message after it.
                question_index = next(
                    (
                        index
                        for index in range(len(assembled) - 1, -1, -1)
                        if isinstance(assembled[index], UserMessage)
                        and not is_input_context(assembled[index])
                    ),
                    None,
                )
            calls.update(call.id for call in message.tool_calls)
            continue
        if isinstance(message, ToolResultMessage) and message.tool_call_id in calls:
            if isinstance(message.details, MentionAnswerDetails):
                answered.append(message.details.agent_name)
            content = mention_input_text(message)
            assembled.append(
                UserMessage(
                    id=message.id,
                    content=content,
                    metadata=PromptMetadata(token_count=token_counter(content)),
                )
            )
            continue
        assembled.append(message)
    if question_index is not None:
        question = assembled[question_index]
        if isinstance(question, UserMessage) and isinstance(question.content, str):
            content = _marked_mentions(question.content, answered)
            if content != question.content:
                assembled[question_index] = question.model_copy(
                    update={"content": content}
                )
    return assembled


def partial_mention_answer(
    texts: Sequence[str], status: RunStatus | None, failure: RunFailure | None
) -> str:
    """What a named agent wrote while its call had no result. Only a user's
    stop, also during a wait, adds the note that the user stopped it: a
    cancelled run with no failure, or one stopped by the user. An agent that
    waits, failed, timed out, lost its approval or hit its step limit gets no
    note."""
    stopped = status is RunStatus.CANCELLED and (
        failure is None or failure.kind is RunFailureKind.STOPPED_BY_USER
    )
    return "\n\n".join([*texts, *([MENTION_STOPPED_NOTE] if stopped else [])])


def partial_mention_answers(response_id: int) -> dict[int, str]:
    """What each named agent of a root response wrote, by agent, from its own
    chat (`partial_mention_answer`)."""
    with get_session_with_current_tenant() as db_session:
        written = named_agent_texts(db_session, response_id)
    return {
        persona_id: answer
        for persona_id, agent in written.items()
        if (answer := partial_mention_answer(agent.texts, agent.status, agent.failure))
    }


def _partial_from_runs(response: ChatResponseSnapshot) -> dict[int, str]:
    """What each named agent wrote, from the response's own child runs: the
    agent's chat can save its text after the root saves."""
    agents = {
        call.tool_call_id: agent_id
        for call in response.tool_calls
        if (
            agent_id := scripted_mention_agent_id(
                call.tool_name, call.tool_call_id, call.tool_call_arguments
            )
        )
        is not None
    }
    written: dict[int, str] = {}
    for child in response.response.child_runs if response.response else []:
        agent_id = agents.get(child.parent_tool_call_id or "")
        texts = [text for step in child.steps if (text := step.message.text.strip())]
        answer = partial_mention_answer(texts, child.status, child.failure)
        if agent_id is not None and answer:
            written[agent_id] = answer
    return written


def with_mention_answers(
    response: ChatResponseSnapshot, *, response_id: int | None = None
) -> ChatResponseSnapshot:
    """The response with its named agents' answers, each under its agent's
    name, before its own text: the saved text that search, exports and
    clients that read only text show. The model's history reads the saved
    steps, so the answers reach it once; usage comes from the model runs, so
    the text charges nothing again."""
    texts = {
        agent_id: call.tool_call_response or ""
        for call in response.tool_calls
        if (
            agent_id := scripted_mention_agent_id(
                call.tool_name, call.tool_call_id, call.tool_call_arguments
            )
        )
        is not None
    }
    if not texts:
        return response
    if any(not text.strip() for text in texts.values()):
        # A call that a stop left with no result reads what its agent wrote
        # before the stop.
        written = (
            partial_mention_answers(response_id) if response_id is not None else {}
        ) | _partial_from_runs(response)
        texts = {
            agent_id: text if text.strip() else written.get(agent_id, "")
            for agent_id, text in texts.items()
        }
    with get_session_with_current_tenant() as db_session:
        names = get_persona_names(db_session, list(texts))
    answers = "\n\n".join(
        # The answer's citation numbers are its own run's, which this text
        # keeps no map of.
        f"{names.get(agent_id) or 'Agent'}:\n" + text_without_citations(text)
        for agent_id, text in texts.items()
    )
    # The text of a step that ended the turn quietly is not shown
    # (`QuietEnd`), so it is not saved.
    ended = response.response is not None and any(
        call.name == END_TURN_TOOL_NAME
        and (rendering := response.presentation.get(step.message.id or "")) is not None
        and rendering.ends_quietly
        for step in response.response.steps[-1:]
        for call in step.message.tool_calls
    )
    own = "" if ended else response.answer or ""
    return response.model_copy(
        update={"answer": f"{answers}\n\n{own}" if own else answers}
    )
