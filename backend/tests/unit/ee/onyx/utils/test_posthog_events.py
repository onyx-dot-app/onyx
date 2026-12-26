"""Wire-level tests for the PostHog events that Onyx sends.

Each test uses a real `Posthog` client with `send=False`. Its `before_send`
hook records the final event message, so no request reaches PostHog.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from posthog import Posthog

from ee.onyx.utils import posthog_client as ee_posthog_client
from ee.onyx.utils import telemetry as ee_telemetry
from onyx.utils import client_ip as client_ip_mod

SentEvents = list[dict[str, Any]]


def _recording_client(sent: SentEvents) -> Posthog:
    def record(msg: dict[str, Any]) -> dict[str, Any]:
        sent.append(msg)
        return msg

    return Posthog(
        project_api_key="phc_test",
        host="http://127.0.0.1:9",
        send=False,
        before_send=record,
    )


@pytest.fixture
def app_events(monkeypatch: pytest.MonkeyPatch) -> Iterator[SentEvents]:
    sent: SentEvents = []
    client = _recording_client(sent)
    monkeypatch.setattr(ee_telemetry, "posthog", client)
    monkeypatch.setattr(ee_posthog_client, "posthog", client)
    yield sent
    client.shutdown()


@pytest.fixture
def marketing_events(monkeypatch: pytest.MonkeyPatch) -> Iterator[SentEvents]:
    sent: SentEvents = []
    client = _recording_client(sent)
    monkeypatch.setattr(ee_posthog_client, "marketing_posthog", client)
    yield sent
    client.shutdown()


def _summary(msg: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    """The event name, distinct_id and the given event properties of a message."""
    return {
        "event": msg["event"],
        "distinct_id": msg["distinct_id"],
        "properties": {k: msg["properties"].get(k) for k in keys},
    }


def test_event_telemetry_sends_event_with_client_ip(app_events: SentEvents) -> None:
    token = client_ip_mod._CLIENT_IP_CONTEXTVAR.set("8.8.8.8")
    try:
        ee_telemetry.event_telemetry(
            distinct_id="u-1",
            event="user_signed_up",
            properties={"email": "user@example.com"},
        )
    finally:
        client_ip_mod._CLIENT_IP_CONTEXTVAR.reset(token)

    assert [_summary(m, ["email", "$ip"]) for m in app_events] == [
        {
            "event": "user_signed_up",
            "distinct_id": "u-1",
            "properties": {"email": "user@example.com", "$ip": "8.8.8.8"},
        }
    ]


def test_event_telemetry_omits_ip_outside_a_request(app_events: SentEvents) -> None:
    ee_telemetry.event_telemetry(
        distinct_id="u-1",
        event="user_signed_up",
        properties={"email": "user@example.com"},
    )

    assert len(app_events) == 1
    assert app_events[0]["event"] == "user_signed_up"
    assert app_events[0]["distinct_id"] == "u-1"
    assert app_events[0]["properties"]["email"] == "user@example.com"
    assert "$ip" not in app_events[0]["properties"]


def test_identify_user_sets_person_properties(app_events: SentEvents) -> None:
    token = client_ip_mod._CLIENT_IP_CONTEXTVAR.set("8.8.8.8")
    try:
        ee_telemetry.identify_user(
            distinct_id="u-1",
            properties={"email": "user@example.com"},
        )
    finally:
        client_ip_mod._CLIENT_IP_CONTEXTVAR.reset(token)

    assert [(m["distinct_id"], m["$set"]) for m in app_events] == [
        ("u-1", {"email": "user@example.com", "$ip": "8.8.8.8"})
    ]


def test_marketing_signup_syncs_both_projects(
    app_events: SentEvents, marketing_events: SentEvents
) -> None:
    ee_posthog_client.capture_and_sync_with_alternate_posthog(
        alternate_distinct_id="marketing-anon-1",
        event="user_signed_up",
        properties={"email": "user@example.com", "onyx_cloud_user_id": "u-1"},
    )

    signup_props = {"email": "user@example.com", "onyx_cloud_user_id": "u-1"}
    assert [(m["distinct_id"], m.get("$set")) for m in marketing_events] == [
        ("marketing-anon-1", signup_props),
        ("marketing-anon-1", None),
    ]
    assert _summary(marketing_events[1], list(signup_props)) == {
        "event": "user_signed_up",
        "distinct_id": "marketing-anon-1",
        "properties": signup_props,
    }
    assert [(m["distinct_id"], m["$set"]) for m in app_events] == [
        ("u-1", {"email": "user@example.com"})
    ]


def test_alias_user_links_anonymous_id(app_events: SentEvents) -> None:
    ee_posthog_client.alias_user(distinct_id="u-1", anonymous_id="anon-1")

    assert [_summary(m, ["alias"]) for m in app_events] == [
        {
            "event": "$create_alias",
            "distinct_id": "anon-1",
            "properties": {"alias": "u-1"},
        }
    ]
