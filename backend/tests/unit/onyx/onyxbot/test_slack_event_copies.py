"""Slack sends an event again when its ack is late. One client runs it one time,
and a copy still runs when the first delivery failed or its process stopped."""

from collections.abc import Callable, Iterator
from unittest.mock import MagicMock, patch

import pytest
from slack_sdk.errors import SlackClientNotConnectedError
from slack_sdk.socket_mode.request import SocketModeRequest

from onyx.onyxbot.slack import listener, utils
from onyx.onyxbot.slack.utils import TenantSocketModeClient

_MENTION = {"type": "app_mention", "channel": "C1", "text": "hi", "ts": "1.0"}


@pytest.fixture
def new_client() -> Iterator[Callable[[], TenantSocketModeClient]]:
    clients: list[TenantSocketModeClient] = []

    def build() -> TenantSocketModeClient:
        web_client = MagicMock()
        web_client.auth_test.return_value = {"user_id": "U1", "bot_id": "B1"}
        client = TenantSocketModeClient(
            tenant_id="slack-event-copies",
            slack_bot_id=1,
            app_token="xapp-test",
            web_client=web_client,
        )
        client.current_session = MagicMock()
        client.current_session.is_active.return_value = False
        clients.append(client)
        return client

    yield build
    for client in clients:
        client.close()


@pytest.fixture
def client(
    new_client: Callable[[], TenantSocketModeClient],
) -> TenantSocketModeClient:
    return new_client()


@pytest.fixture
def answer(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The answer to an event. It returns True when it fails, as `handle_message`."""
    answer = MagicMock(return_value=False)
    monkeypatch.setattr(listener, "_check_tenant_gated", lambda *_: False)
    monkeypatch.setattr(listener, "prefilter_requests", lambda *_: True)
    monkeypatch.setattr(listener, "build_request_details", MagicMock())
    monkeypatch.setattr(listener, "get_session_with_current_tenant", MagicMock())
    monkeypatch.setattr(
        listener,
        "get_slack_channel_config_for_bot_and_channel",
        MagicMock(return_value=MagicMock(channel_config={})),
    )
    monkeypatch.setattr(listener, "schedule_feedback_reminder", MagicMock())
    monkeypatch.setattr(listener, "remove_scheduled_feedback_reminder", MagicMock())
    monkeypatch.setattr(listener, "handle_message", answer)
    return answer


def _deliver(
    client: TenantSocketModeClient,
    envelope_id: str,
    event_id: str | None = "Ev1",
    event: dict[str, str] = _MENTION,
) -> None:
    payload = {"event": event} | ({"event_id": event_id} if event_id else {})
    request = SocketModeRequest(
        type="events_api", envelope_id=envelope_id, payload=payload
    )
    listener.create_process_slack_event()(client, request)


def test_copy_is_acknowledged_but_not_answered(
    client: TenantSocketModeClient, answer: MagicMock
) -> None:
    with patch.object(client, "send_socket_mode_response") as ack:
        for envelope_id in ("first", "retry 1", "retry 2"):
            _deliver(client, envelope_id)
        _deliver(client, "other question", event_id="Ev2")

    assert answer.call_count == 2
    # Without an ack, Slack sends the event again.
    assert ack.call_count == 4


def test_each_message_of_a_thread_is_answered_once(
    client: TenantSocketModeClient, answer: MagicMock
) -> None:
    """The bot also answers untagged replies in its threads. Same text, thread and
    sender do not make a copy: only the event id does."""
    reply = {**_MENTION, "type": "message", "thread_ts": "1.0", "ts": "2.0"}
    thread = [
        _MENTION,
        reply,
        {**reply, "ts": "3.0"},
        {**reply, "bot_id": "B_OTHER"},
        # The mention of the same message arrives as a second event.
        {**reply, "type": "app_mention"},
    ]
    for number, event in enumerate(thread):
        for delivery in ("first", "retry"):
            _deliver(client, f"{delivery} {number}", f"Ev{number}", event)

    assert answer.call_count == len(thread)


def test_each_click_on_stop_runs_once(
    client: TenantSocketModeClient, answer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop = MagicMock()
    monkeypatch.setitem(
        listener._ASSISTANT_EVENT_HANDLERS, "agent_session_stopped", stop
    )
    event = {"type": "agent_session_stopped", "channel": "C1", "thread_ts": "1.0"}
    for event_id in ("Ev1", "Ev1", "Ev2"):
        _deliver(client, "envelope", event_id, event)

    assert stop.call_count == 2
    answer.assert_not_called()


@pytest.mark.parametrize("failure", [RuntimeError("lookup failed"), [True]])
def test_copy_runs_when_the_first_delivery_failed(
    client: TenantSocketModeClient,
    answer: MagicMock,
    failure: Exception | list[bool],
) -> None:
    answer.side_effect = failure
    _deliver(client, "first")
    answer.side_effect = None
    _deliver(client, "retry 1")
    _deliver(client, "retry 2")

    assert answer.call_count == 2


def test_copy_runs_when_the_gate_check_failed(
    client: TenantSocketModeClient, answer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = MagicMock(side_effect=[ConnectionError("cache is down"), False])
    monkeypatch.setattr(listener, "_check_tenant_gated", gate)
    _deliver(client, "first")
    answer.assert_not_called()

    _deliver(client, "retry 1")
    answer.assert_called_once()


def test_copy_does_not_run_while_a_failed_event_is_cleaned_up(
    client: TenantSocketModeClient, answer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def clean_up(**_: object) -> None:
        _deliver(client, "retry 1")
        raise ConnectionError("Slack is away")

    monkeypatch.setattr(listener, "remove_scheduled_feedback_reminder", clean_up)
    answer.side_effect = [True, False]
    _deliver(client, "first")
    assert answer.call_count == 1

    _deliver(client, "retry 2")
    _deliver(client, "retry 3")
    assert answer.call_count == 2


def test_copy_runs_when_the_first_ack_failed(
    client: TenantSocketModeClient, answer: MagicMock
) -> None:
    with (
        patch.object(
            client,
            "send_socket_mode_response",
            side_effect=SlackClientNotConnectedError("socket is gone"),
        ),
        pytest.raises(SlackClientNotConnectedError),
    ):
        _deliver(client, "first")
    answer.assert_not_called()

    _deliver(client, "retry 1")
    answer.assert_called_once()


def test_next_client_runs_the_events_of_a_stopped_one(
    new_client: Callable[[], TenantSocketModeClient], answer: MagicMock
) -> None:
    """Two bots of one workspace are two clients too, and each one answers."""
    _deliver(new_client(), "first")
    _deliver(new_client(), "retry 1")

    assert answer.call_count == 2


def test_request_without_an_event_id_always_runs(
    client: TenantSocketModeClient, answer: MagicMock
) -> None:
    for envelope_id in ("a", "b"):
        _deliver(client, envelope_id, event_id=None)

    assert answer.call_count == 2


def test_only_the_newest_ids_stay_in_memory(
    client: TenantSocketModeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(utils, "_MAX_STARTED_EVENTS", 2)

    assert all(client.start_event(event_id) for event_id in ("a", "b", "c"))
    assert not client.start_event("b")
    assert client.start_event("a")
    assert len(client._started_events) == 2
