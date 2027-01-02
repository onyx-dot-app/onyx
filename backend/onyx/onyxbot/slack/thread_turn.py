import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from functools import partial
from uuid import UUID

from pydantic import TypeAdapter

from onyx.agents.models import RunStatus
from onyx.cache.factory import get_cache_backend
from onyx.chat.chat_processing_checker import (
    get_processing_stream,
    is_chat_session_processing,
)
from onyx.chat.models import (
    AnswerStreamPart,
    ChatBasicResponse,
    ChatResponseOutcome,
)
from onyx.chat.process_message import (
    dispatch_pending_chat_messages,
    handle_stream_message_objects,
    remove_answer_citations,
)
from onyx.chat.stream_buffer import read_stream_chunks
from onyx.configs.chat_configs import (
    CHAT_RESPONSE_WAIT_TIMEOUT_S,
    CHAT_RESUME_POLL_INTERVAL_S,
)
from onyx.context.search.models import SearchDoc
from onyx.db.chat import get_chat_message, translate_db_message_to_chat_message_detail
from onyx.db.chat_response import load_child_responses
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.integrations.models import ApprovalMode
from onyx.onyxbot.slack.answer_view import apply_part
from onyx.onyxbot.slack.blocks import (
    WAITING_FOR_ANSWER_TEXT,
    WAITING_FOR_APPROVAL_TEXT,
    build_rejected_files_block,
    build_slack_response_blocks,
    build_tool_approval_blocks,
    build_tool_question_blocks,
)
from onyx.onyxbot.slack.delivery import AnswerDelivery
from onyx.onyxbot.slack.models import (
    SlackAnswerView,
    SlackContext,
    ThreadTurnContext,
    TurnOutcome,
)
from onyx.prompts.slack_bot import NO_REPLY
from onyx.server.query_and_chat.models import MessageResponseIDInfo, SendMessageRequest
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.session_loading import (
    load_session_tools,
    translate_assistant_message_to_packets,
)
from onyx.server.query_and_chat.streaming_models import (
    CitationInfo,
    OverallStop,
    Packet,
)
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    CURRENT_USER_ID_CONTEXTVAR,
)

logger = setup_logger()

_PART = TypeAdapter[AnswerStreamPart](AnswerStreamPart)
_WRITER_FINAL_FLUSH_GRACE_S = 10.0
# Slack takes at most 50 blocks in a message.
_MAX_BLOCKS = 50

# A thread message can wait this long for a turn that the web chat or an
# approval started in the same session.
_SESSION_IDLE_WAIT_S = 600.0

# Untagged replies reach the bot until this long after its last turn in the
# thread. A tag after that reuses the thread's session and starts the time again.
_BOT_THREAD_TTL_S = 30 * 24 * 60 * 60
# Many people can each have a session in one thread (DMs and private answers).
_MAX_THREAD_SESSIONS = 100
_DELIVERY_CLAIM_TTL_S = 24 * 60 * 60
_DELIVERING = b"delivering"
_DELIVERED = b"delivered"
# Long enough for a delivery to post the cards of a wait.
_CLAIM_WAIT_S = 60.0

_thread_locks: dict[str, tuple[threading.Lock, int]] = {}
_thread_locks_guard = threading.Lock()


@contextmanager
def one_turn_per_thread(channel: str, slack_thread_id: str | None) -> Iterator[None]:
    """A Slack thread's messages share one chat session, which runs one turn at
    a time. A message that arrives while a turn runs waits for it here."""
    if slack_thread_id is None:
        yield
        return
    key = f"{CURRENT_TENANT_ID_CONTEXTVAR.get()}:{channel}:{slack_thread_id}"
    with _thread_locks_guard:
        lock, users = _thread_locks.get(key, (threading.Lock(), 0))
        _thread_locks[key] = (lock, users + 1)
    try:
        with lock:
            yield
    finally:
        with _thread_locks_guard:
            lock, users = _thread_locks[key]
            if users == 1:
                del _thread_locks[key]
            else:
                _thread_locks[key] = (lock, users - 1)


def _bot_thread_key(slack_bot_id: int, channel: str, thread_ts: str) -> str:
    return f"onyxbot_thread_sessions:{slack_bot_id}:{channel}:{thread_ts}"


def remember_bot_thread(
    slack_bot_id: int, channel: str, thread_ts: str, chat_session_id: UUID
) -> None:
    """Record that the bot has a session in the thread. The cache answers
    "is the bot in this thread?" for every thread reply in its channels, so
    that check does not read chat_session."""
    cache = get_cache_backend()
    key = _bot_thread_key(slack_bot_id, channel, thread_ts)
    cache.set_add(key, str(chat_session_id))
    cache.expire(key, _BOT_THREAD_TTL_S)


def _session_seen_key(chat_session_id: UUID) -> str:
    return f"onyxbot_session_seen_ts:{chat_session_id}"


def remember_seen_message(chat_session_id: UUID, message_ts: str) -> None:
    """Record the newest Slack message that the session took in."""
    get_cache_backend().set(
        _session_seen_key(chat_session_id), message_ts, ex=_BOT_THREAD_TTL_S
    )


def seen_message_ts(chat_session_id: UUID) -> str | None:
    seen = get_cache_backend().get(_session_seen_key(chat_session_id))
    return seen.decode() if seen is not None else None


def bot_is_in_thread(slack_bot_id: int, channel: str, thread_ts: str) -> bool:
    return get_cache_backend().exists(_bot_thread_key(slack_bot_id, channel, thread_ts))


def bot_thread_session_ids(
    slack_bot_id: int, channel: str, thread_ts: str
) -> list[UUID]:
    members = get_cache_backend().set_members(
        _bot_thread_key(slack_bot_id, channel, thread_ts), limit=_MAX_THREAD_SESSIONS
    )
    return [UUID(member.decode()) for member in members]


def wait_until_session_idle(chat_session_id: UUID) -> None:
    """Wait for a turn that this process did not start, or for the last turn's
    storage to drain. After the wait, the turn reports a busy session."""
    cache = get_cache_backend()
    deadline = time.monotonic() + _SESSION_IDLE_WAIT_S
    while (
        is_chat_session_processing(chat_session_id, cache)
        and time.monotonic() < deadline
    ):
        time.sleep(CHAT_RESUME_POLL_INTERVAL_S)


def live_parts(
    new_msg_req: SendMessageRequest,
    user: User,
    usage_user_id: UUID,
    additional_context: str | None,
    slack_context: SlackContext | None,
    response_future: Future[ChatResponseOutcome],
) -> Iterator[AnswerStreamPart]:
    token = CURRENT_USER_ID_CONTEXTVAR.set(str(usage_user_id))
    try:
        yield from handle_stream_message_objects(
            new_msg_req=new_msg_req,
            user=user,
            additional_context=additional_context,
            slack_context=slack_context,
            response_future=response_future,
            approval_mode=ApprovalMode.INTERACTIVE,
        )
    finally:
        CURRENT_USER_ID_CONTEXTVAR.reset(token)


def live_answer(
    response_future: Future[ChatResponseOutcome], message_id: int
) -> ChatBasicResponse:
    outcome = response_future.result(timeout=CHAT_RESPONSE_WAIT_TIMEOUT_S)
    text = outcome.response.answer or ""
    return ChatBasicResponse(
        answer=text,
        answer_citationless=remove_answer_citations(text),
        top_documents=outcome.response.top_documents,
        citation_info=outcome.response.citation_info,
        message_id=message_id,
        error_msg=outcome.error,
    )


def resumed_parts(chat_session_id: UUID, stream_id: int) -> Iterator[AnswerStreamPart]:
    cache = get_cache_backend()
    cursor = 0
    writer_stopped_at: float | None = None
    while True:
        read = read_stream_chunks(cache, chat_session_id, stream_id, cursor)
        if read is None or read.gap:
            return
        for block in read.blocks:
            for line in block.splitlines():
                if line:
                    yield _PART.validate_json(line)
        cursor = read.next_cursor
        if read.blocks:
            continue
        if read.done:
            return
        if writer_stopped_at is None and not is_chat_session_processing(
            chat_session_id, cache
        ):
            writer_stopped_at = time.monotonic()
        if (
            writer_stopped_at is not None
            and time.monotonic() - writer_stopped_at >= _WRITER_FINAL_FLUSH_GRACE_S
        ):
            return
        time.sleep(CHAT_RESUME_POLL_INTERVAL_S)


def completed_parts(user_id: UUID, response_id: int) -> list[AnswerStreamPart]:
    """The parts of a response that already completed, or none. A fast answer
    can end before its stream is read; its saved record then stands in, with
    the replay of its steps for the files that they made."""
    with get_session_with_current_tenant() as db_session:
        message = get_chat_message(response_id, user_id, db_session)
        if message.response_status != RunStatus.COMPLETE:
            return []
        replayed = translate_assistant_message_to_packets(
            message,
            load_session_tools([message], db_session),
            db_session,
            child_responses=load_child_responses(db_session, [message]),
        )
    return [
        MessageResponseIDInfo(
            user_message_id=None, reserved_assistant_message_id=response_id, mentions=[]
        ),
        *(packet for packet in replayed if not isinstance(packet.obj, OverallStop)),
        Packet(
            placement=Placement(turn_index=0), obj=OverallStop(stop_reason="finished")
        ),
    ]


def saved_answer(user_id: UUID, message_id: int) -> ChatBasicResponse:
    with get_session_with_current_tenant() as db_session:
        detail = translate_db_message_to_chat_message_detail(
            get_chat_message(message_id, user_id, db_session)
        )
    top_documents = [
        SearchDoc.from_saved_search_doc(doc) for doc in detail.context_docs or []
    ]
    document_ids = {doc.document_id for doc in top_documents}
    return ChatBasicResponse(
        answer=detail.message,
        answer_citationless=remove_answer_citations(detail.message),
        top_documents=top_documents,
        citation_info=[
            CitationInfo(citation_number=number, document_id=document_id)
            for number, document_id in (detail.citations or {}).items()
            if document_id in document_ids
        ],
        message_id=message_id,
        error_msg=detail.error,
    )


def continue_response(
    chat_session_id: UUID,
    user_id: UUID,
    response_id: int,
    start_delivery: Callable[[], tuple[AnswerDelivery, ThreadTurnContext]],
) -> TurnOutcome | None:
    """Continue a response after the user's decision or answer was saved, and
    post the rest of it. None when nothing is left to post here."""
    dispatch_pending_chat_messages(
        chat_session_id, user_id, decided_response_id=response_id
    )
    cache = get_cache_backend()
    # A repeated click, a click on another card that "Approve for this chat"
    # already decided, or a reply that races a click must not post the same
    # answer again. A delivery that runs while this input was saved can still
    # be posting the cards of the last wait: this one waits for it to end.
    claim = f"onyxbot_continuation_delivery:{response_id}"
    deadline = time.monotonic() + _CLAIM_WAIT_S
    while not cache.set_if_absent(claim, _DELIVERING, ex=_DELIVERY_CLAIM_TTL_S):
        if cache.get(claim) == _DELIVERED or time.monotonic() >= deadline:
            return None
        time.sleep(CHAT_RESUME_POLL_INTERVAL_S)
    try:
        stream = get_processing_stream(chat_session_id, cache)
        if stream is not None and stream.resumed and response_id in stream.response_ids:
            parts: Iterator[AnswerStreamPart] = resumed_parts(
                chat_session_id, stream.stream_id
            )
        else:
            completed = completed_parts(user_id, response_id)
            if not completed:
                cache.delete(claim)
                return None
            parts = iter(completed)
        delivery, context = start_delivery()
        outcome = run_thread_turn(
            parts, partial(saved_answer, user_id), delivery, context
        )
    except Exception:
        cache.delete(claim)
        raise
    # The response waits for the user again, or its answer did not post: a
    # later decision or answer delivers it.
    if outcome in (TurnOutcome.AWAITING_USER, TurnOutcome.FAILED):
        cache.delete(claim)
    else:
        cache.set(claim, _DELIVERED, ex=_DELIVERY_CLAIM_TTL_S)
    return outcome


def run_thread_turn(
    parts: Iterator[AnswerStreamPart],
    final_answer: Callable[[int], ChatBasicResponse],
    delivery: AnswerDelivery,
    context: ThreadTurnContext,
) -> TurnOutcome:
    view = SlackAnswerView()
    delivery.start()
    try:
        for part in parts:
            if apply_part(view, part):
                delivery.set_status(view.status)
        outcome = view.outcome
        if outcome is TurnOutcome.STOPPED:
            delivery.fail(None)
            return outcome
        if outcome is TurnOutcome.AWAITING_USER:
            # The continuation has no context of this message, so the notice
            # of its unreadable files goes with the cards.
            cards = [build_tool_approval_blocks(r) for r in view.pending_approvals] + [
                build_tool_question_blocks(r, reply_needs_tag=context.replies_need_tag)
                for r in view.pending_questions
            ]
            if context.rejected_files:
                cards.append([build_rejected_files_block(context.rejected_files)])
            delivery.wait_for_user(
                view.text,
                cards,
                # A reply answers no question while an approval waits.
                WAITING_FOR_APPROVAL_TEXT
                if view.pending_approvals
                else WAITING_FOR_ANSWER_TEXT,
            )
            return outcome
        if view.error is not None and view.error.error_code == (
            OnyxErrorCode.APPROVAL_PENDING.code
        ):
            delivery.fail(view.error.error)
            return TurnOutcome.AWAITING_USER
        if outcome is TurnOutcome.FAILED:
            logger.error(
                "Slack answer failed: stop=%s error=%s",
                view.stop_reason,
                view.error.error if view.error else None,
            )
            delivery.fail(
                failure_text(
                    context,
                    view.error.error
                    if view.error
                    else f"The answer stopped: {view.stop_reason}",
                )
            )
            return TurnOutcome.FAILED
        if view.message_id is None:
            raise RuntimeError("Bug: a finished turn names its message")
        return _finish(view, final_answer(view.message_id), delivery, context)
    except Exception as e:
        logger.exception("Unable to answer in Slack")
        delivery.fail(failure_text(context, str(e)))
        return TurnOutcome.FAILED


def failure_text(context: ThreadTurnContext, detail: str) -> str | None:
    if not context.show_errors:
        return None
    return f"Encountered exception when trying to answer: \n\n```{detail}```"


def _finish(
    view: SlackAnswerView,
    answer: ChatBasicResponse,
    delivery: AnswerDelivery,
    context: ThreadTurnContext,
) -> TurnOutcome:
    if answer.error_msg:
        logger.error("Slack answer failed: %s", answer.error_msg)
        delivery.fail(failure_text(context, answer.error_msg))
        return TurnOutcome.FAILED
    if answer.answer.strip() == NO_REPLY:
        delivery.fail(None)
        return TurnOutcome.FINISHED
    if (
        context.channel_tags
        and view.internal_search_returned
        and not answer.citation_info
        and not answer.top_documents
    ):
        channel_names = ", ".join(f"#{tag.tag_value}" for tag in context.channel_tags)
        answer = answer.model_copy(
            update={
                "answer": f"No indexed data found for {channel_names}. "
                "This channel may not be indexed, or there may be no messages "
                "matching your query within it."
            }
        )
    if not answer.answer and context.drop_docs_only_answer:
        logger.notice(
            "Unable to find answer - not responding since the "
            "`ONYX_BOT_DISABLE_DOCS_ONLY_ANSWER` env variable is set"
        )
        delivery.fail(None)
        return TurnOutcome.FAILED
    if context.drop_uncited_answer and not answer.citation_info:
        logger.error(
            "Unable to find citations to answer: '%s' - not answering!", answer.answer
        )
        delivery.fail(
            "Found no citations or quotes when trying to answer."
            if context.show_errors
            else None
        )
        return TurnOutcome.FAILED

    blocks = build_slack_response_blocks(
        answer=answer,
        message_info=context.message_info,
        channel_conf=context.channel_conf,
        skip_ai_feedback=True,
        offer_ephemeral_publication=context.offer_ephemeral_publication,
        skip_restated_question=context.skip_restated_question,
    )
    notice = (
        [build_rejected_files_block(context.rejected_files)]
        if context.rejected_files
        else []
    )
    delivery.finish(blocks[: _MAX_BLOCKS - len(notice)] + notice)
    delivery.upload_files(view.generated_file_ids)
    return TurnOutcome.FINISHED
