"""Delivery of a response that continues after a Slack click or reply."""

import threading
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

from onyx.onyxbot.slack.files import upload_generated_files
from onyx.onyxbot.slack.listener import sanitize_slack_payload
from onyx.onyxbot.slack.models import TurnOutcome
from onyx.onyxbot.slack.thread_turn import continue_response

_TURN = "onyx.onyxbot.slack.thread_turn"


class _Cache:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}
        # Set once a delivery found the claim taken and checked its state.
        self.checked = threading.Event()

    def set_if_absent(self, key: str, value: bytes, **_kw: Any) -> bool:
        return self.values.setdefault(key, value) is value

    def get(self, key: str) -> bytes | None:
        value = self.values.get(key)
        self.checked.set()
        return value

    def set(self, key: str, value: bytes, **_kw: Any) -> None:
        self.values[key] = value

    def delete(self, key: str) -> None:
        self.values.pop(key, None)


def _continue(cache: _Cache, run: MagicMock) -> TurnOutcome | None:
    with (
        patch(f"{_TURN}.get_cache_backend", return_value=cache),
        patch(f"{_TURN}.dispatch_pending_chat_messages"),
        patch(f"{_TURN}.get_processing_stream", return_value=None),
        patch(f"{_TURN}.completed_parts", return_value=[MagicMock()]),
        patch(f"{_TURN}.run_thread_turn", run),
        patch(f"{_TURN}.CHAT_RESUME_POLL_INTERVAL_S", 0.01),
    ):
        return continue_response(
            uuid4(), uuid4(), 7, lambda: (MagicMock(), MagicMock())
        )


def test_input_saved_during_a_delivery_is_posted_after_it() -> None:
    """A click on a card that the running delivery just posted takes over
    once that delivery lets go, instead of dropping its answer."""
    cache = _Cache()
    cache.set("onyxbot_continuation_delivery:7", b"delivering")
    run = MagicMock(return_value=TurnOutcome.FINISHED)
    result: list[TurnOutcome | None] = []
    waiter = threading.Thread(target=lambda: result.append(_continue(cache, run)))
    waiter.start()
    assert cache.checked.wait(timeout=5)
    run.assert_not_called()

    cache.delete("onyxbot_continuation_delivery:7")
    waiter.join(timeout=5)

    assert result == [TurnOutcome.FINISHED]
    assert cache.get("onyxbot_continuation_delivery:7") == b"delivered"


def test_a_delivered_response_is_not_posted_again() -> None:
    cache = _Cache()
    cache.set("onyxbot_continuation_delivery:7", b"delivered")
    run = MagicMock()

    assert _continue(cache, run) is None
    run.assert_not_called()


def test_unreadable_answer_file_is_left_out() -> None:
    store = MagicMock()
    store.read_file_record.side_effect = [RuntimeError("S3 down"), MagicMock()]
    client = MagicMock()

    with patch("onyx.onyxbot.slack.files.get_default_file_store", return_value=store):
        upload_generated_files(client, "C1", "1.0", ["gone", "kept"])

    uploads = client.files_upload_v2.call_args.kwargs["file_uploads"]
    assert len(uploads) == 1


def test_shortcut_message_content_is_not_logged() -> None:
    sanitized = sanitize_slack_payload(
        {"type": "message_action", "message": {"ts": "1.0", "text": "secret"}}
    )

    assert sanitized["message"] == {"ts": "1.0"}
