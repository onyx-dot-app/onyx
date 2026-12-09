from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.models.blocks import Block

from onyx.onyxbot.slack.blocks import WAITING_FOR_APPROVAL_TEXT, build_waiting_blocks
from onyx.onyxbot.slack.constants import THINKING_STATUS
from onyx.onyxbot.slack.files import upload_generated_files
from onyx.onyxbot.slack.models import SlackMessageInfo
from onyx.onyxbot.slack.utils import respond_in_thread_or_channel
from onyx.utils.logger import setup_logger

logger = setup_logger()

_POSTED_ANSWER_TEXT = "Hello! Onyx has some results for you!"


def _error(e: SlackApiError | OSError) -> object:
    """A status call fails on a Slack refusal or on the network; the status is
    best effort, so the answer still posts."""
    return e.response.get("error") if isinstance(e, SlackApiError) else e


class AnswerDelivery:
    """Shows a turn's progress as the thread status, then posts the whole
    answer as one message.

    While the status shows, the thread's agent session is `processing`, which
    is what shows Slack's Stop button. Slack keeps a session in that state
    after the answer is posted, so ending the turn sets it back to `active`.
    Slack refuses the step text without the assistant:write scope; it then
    stays off for the turn, and the session still returns to `active`."""

    def __init__(
        self,
        client: WebClient,
        message_info: SlackMessageInfo,
        thread_ts: str | None,
        receiver_ids: list[str] | None,
    ) -> None:
        self._client = client
        self._message_info = message_info
        self._thread_ts = thread_ts
        self._receiver_ids = receiver_ids
        self._status_thread = (
            None if message_info.is_slash_command else message_info.thread_to_respond
        )
        self._processing = False
        self._steps_on = True
        self._session_on = True

    def set_status(self, status: str) -> None:
        if self._status_thread is None:
            return
        if status and not self._processing:
            self._processing = self._set_session(
                "processing", initiator_user_id=self._message_info.sender_id
            )
        if self._steps_on:
            try:
                self._client.assistant_threads_setStatus(
                    channel_id=self._message_info.channel_to_respond,
                    thread_ts=self._status_thread,
                    status=status,
                )
            except (SlackApiError, OSError) as e:
                logger.info("Slack step status is off: %s", _error(e))
                self._steps_on = False
        if not status and self._processing:
            self._set_session("active")
            self._processing = False

    def _set_session(self, status: str, initiator_user_id: str | None = None) -> bool:
        if self._status_thread is None or not self._session_on:
            return False
        try:
            self._client.agents_sessions_setStatus(
                channel_id=self._message_info.channel_to_respond,
                thread_ts=self._status_thread,
                status=status,
                initiator_user_id=initiator_user_id,
            )
        except (SlackApiError, OSError) as e:
            logger.info("Slack agent session is off: %s", _error(e))
            self._session_on = False
            return False
        return True

    def start(self) -> None:
        self.set_status(THINKING_STATUS)

    def finish(self, blocks: list[Block]) -> None:
        self.set_status("")
        self._post(_POSTED_ANSWER_TEXT, blocks)

    def wait_for_user(self, partial_answer: str, cards: list[list[Block]]) -> None:
        self.set_status("")
        self._post(WAITING_FOR_APPROVAL_TEXT, build_waiting_blocks(partial_answer))
        for card in cards:
            self._post(WAITING_FOR_APPROVAL_TEXT, card)

    def fail(self, error_text: str | None) -> None:
        """End the turn, posting `error_text` if there is one: also a user's
        Stop or a NO_REPLY answer."""
        self.set_status("")
        if error_text:
            self._post(error_text)

    def upload_files(self, file_ids: list[str]) -> None:
        # A file in the thread is public, so an ephemeral answer shares none.
        if self._receiver_ids is None:
            upload_generated_files(
                self._client,
                self._message_info.channel_to_respond,
                self._thread_ts,
                file_ids,
            )

    def _post(self, text: str, blocks: list[Block] | None = None) -> None:
        respond_in_thread_or_channel(
            client=self._client,
            channel=self._message_info.channel_to_respond,
            receiver_ids=self._receiver_ids,
            text=text,
            blocks=blocks,
            thread_ts=self._thread_ts,
            # Several source links would each unfurl into a long preview.
            unfurl=False,
            send_as_ephemeral=self._receiver_ids is not None,
        )
