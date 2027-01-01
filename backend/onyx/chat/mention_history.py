"""The conversation that an agent named with `@` reads: the thread before
the question, labelled for that agent. A named child that parks or waits
and runs again rebuilds it from saved rows."""

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.agents.models import CompactionCheckpoint
from onyx.chat.agent_mentions import question_attachments
from onyx.chat.chat_utils import capture_chat_history, convert_chat_history
from onyx.chat.files import chat_upload_path, load_chat_files
from onyx.chat.models import ChatHistoryMessage, SavedAgentContext
from onyx.configs.constants import MessageType
from onyx.db.chat import (
    checkpoint_from_summary,
    find_summary_for_branch,
    get_chat_session_user_files,
    load_message_branch,
)
from onyx.db.chat_subagents import spawning_question
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import ChatMessage
from onyx.db.tools import get_tools
from onyx.db.user_file import prepare_chat_file_inputs
from onyx.file_store.models import ChatLoadedFile
from onyx.llm.models import Message
from onyx.natural_language_processing.utils import get_tokenizer
from onyx.skills.naming import mentioned_persona_id


def mention_thread(
    db_session: Session,
    chat_history: list[ChatMessage],
    persona_id: int,
    *,
    in_sandbox: bool,
) -> tuple[list[Message], CompactionCheckpoint | None]:
    """What the agent `persona_id` that a question names reads before its
    task: the conversation, where each answer that another agent wrote has
    that agent's name before it, then the question's attachments.
    `chat_history` is the branch up to the question. `in_sandbox`: the turn
    has the sandbox, so each attachment names its sandbox path, as in the
    agent's first run."""
    tokenizer = get_tokenizer(None, None)
    captured = capture_chat_history(
        chat_history,
        {tool.id: tool.name for tool in get_tools(db_session)},
        lambda text: len(tokenizer.encode(text)),
        checkpoint := checkpoint_from_summary(
            find_summary_for_branch(db_session, chat_history)
        ),
        turn_agent_id=persona_id,
    )
    descriptors = {
        descriptor["id"]: descriptor
        for message in chat_history
        for descriptor in message.files or []
    }
    files = load_chat_files(
        prepare_chat_file_inputs(list(descriptors.values()), db_session),
        text_file_ids={
            descriptor["id"]
            for message in chat_history
            if message.message_type == MessageType.USER
            for descriptor in message.files or []
        },
    )
    vm_paths = (
        {
            str(user_file.file_id): chat_upload_path(
                str(user_file.file_id), user_file.name
            )
            for user_file in get_chat_session_user_files(
                chat_history[0].chat_session_id, db_session
            )
        }
        if in_sandbox and chat_history
        else {}
    )
    return thread_before_question(captured, files, vm_paths), checkpoint


def thread_before_question(
    captured: list[ChatHistoryMessage],
    files: list[ChatLoadedFile],
    vm_paths: Mapping[str, str],
) -> list[Message]:
    """The captured conversation up to the question, then the question's
    attachments: what a named agent reads before its task, at its start and
    after a wait."""
    converted = convert_chat_history(captured, files, vm_paths)
    return [
        *converted.messages[: converted.input_start],
        *question_attachments(
            converted, skill_message_count=len(captured[-1].skill_messages)
        ),
    ]


def with_mention_thread(
    saved: SavedAgentContext, *, in_sandbox: bool
) -> SavedAgentContext:
    """A child's saved history, after what it read as it started when the
    user named it with `@`. A parked or idle child that runs again rebuilds
    the same history. Other children are unchanged."""
    persona_id = mentioned_persona_id(saved.agent_type)
    if persona_id is None:
        return saved
    with get_session_with_current_tenant() as db_session:
        question = spawning_question(db_session, UUID(saved.agent_id))
        if question is None:
            return saved
        chat_session_id, question_id = question
        chain, _ = load_message_branch(
            chat_session_id, question_id, db_session, any_branch=True
        )
        thread, checkpoint = mention_thread(
            db_session,
            chain,
            persona_id,
            in_sandbox=in_sandbox,
        )
    return saved.model_copy(
        update={
            "messages": [*thread, *saved.messages],
            "checkpoint": saved.checkpoint or checkpoint,
        }
    )
