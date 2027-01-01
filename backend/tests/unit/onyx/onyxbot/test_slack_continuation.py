"""Delivery of a response that continues after a Slack click or reply."""

import threading
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from onyx.agents.models import RunStatus
from onyx.onyxbot.slack.answer_view import apply_part
from onyx.onyxbot.slack.files import upload_generated_files
from onyx.onyxbot.slack.listener import sanitize_slack_payload
from onyx.onyxbot.slack.models import SlackAnswerView, TurnOutcome
from onyx.onyxbot.slack.thread_turn import completed_parts, continue_response
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import CustomToolDelta, Packet

_TURN = "onyx.onyxbot.slack.thread_turn"


class _Cache:
    def __init__(self) -> None:
        self.values: dict[str, bytes] = {}
        # Set once a delivery found the claim taken and checked its state.
        self.checked = threading.Event()

    def set_if_absent(self, key: str, value: bytes, **_kw: Any) -> bool:
        if key in self.values:
            return False
        self.values[key] = value
        return True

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


def test_failed_stream_lookup_lets_the_next_input_deliver() -> None:
    cache = _Cache()
    with (
        patch(f"{_TURN}.get_cache_backend", return_value=cache),
        patch(f"{_TURN}.dispatch_pending_chat_messages"),
        patch(f"{_TURN}.get_processing_stream", return_value=None),
        patch(f"{_TURN}.completed_parts", side_effect=RuntimeError("DB down")),
        pytest.raises(RuntimeError, match="DB down"),
    ):
        continue_response(uuid4(), uuid4(), 7, MagicMock())

    run = MagicMock(return_value=TurnOutcome.FINISHED)
    with patch(f"{_TURN}._CLAIM_WAIT_S", 0):
        assert _continue(cache, run) is TurnOutcome.FINISHED


def test_an_answer_that_ended_before_its_stream_was_read_keeps_its_files() -> None:
    message = MagicMock(response_status=RunStatus.COMPLETE)
    files = CustomToolDelta(tool_name="report", response_type="csv", file_ids=["f-1"])
    with (
        patch(f"{_TURN}.get_session_with_current_tenant"),
        patch(f"{_TURN}.get_chat_message", return_value=message),
        patch(f"{_TURN}.load_session_tools"),
        patch(f"{_TURN}.load_child_responses"),
        patch(
            f"{_TURN}.translate_assistant_message_to_packets",
            return_value=[Packet(placement=Placement(turn_index=0), obj=files)],
        ),
    ):
        parts = completed_parts(uuid4(), 7)

    view = SlackAnswerView()
    for part in parts:
        apply_part(view, part)
    assert view.generated_file_ids == ["f-1"]
    assert view.outcome is TurnOutcome.FINISHED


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
