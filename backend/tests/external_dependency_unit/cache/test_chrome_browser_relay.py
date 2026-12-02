"""The relay between a chat turn and the user's Chrome
(onyx/browser_extension/relay.py), on both cache backends, with the
extension's side played by a thread."""

import json
import secrets
import threading
import time
from collections.abc import Callable
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.browser_extension import relay
from onyx.browser_extension.models import (
    CommandError,
    CommandResult,
    FrameReport,
    GrantReport,
    GrantTab,
    PointerReport,
    Presence,
)
from onyx.browser_extension.relay import ChromeBrowser
from onyx.cache.interface import CacheBackend
from onyx.cache.postgres_backend import PostgresCacheBackend
from onyx.chat.run_store import RESPONSE_OWNER_KEY_PREFIX
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.approval_request import (
    create_approval_request__no_commit,
    record_approval_decision__no_commit,
)
from onyx.db.chat import delete_messages_and_files_from_chat_session
from onyx.db.enums import ApprovalDecidedVia, ApprovalDecision
from onyx.db.models import ApprovalRequest, ChatMessage, ChatSession
from onyx.llm.cancellation import AgentCancelled, CancellationSignal, cancellation_scope
from onyx.tools.models import ToolCallException
from tests.external_dependency_unit.conftest import MakeTestUser

_TENANT = "public"


@pytest.fixture(autouse=True)
def _use_cache(cache: CacheBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay, "_cache", lambda _tenant_id: cache)


def _connect(user_id: UUID, installation_id: UUID | None = None) -> Presence:
    presence = Presence(
        installation_id=installation_id or uuid4(),
        connection_id=uuid4().hex,
        label="Chrome",
        version="1.3",
    )
    relay.claim_presence(_TENANT, user_id, presence)
    return presence


def _bind(
    user_id: UUID, chat_id: UUID, presence: Presence, tab_id: int | None = 1
) -> None:
    relay.bind_chat(
        _TENANT,
        user_id,
        chat_id,
        presence,
        chat_title="Chat",
        window_id=7,
        tab_id=tab_id,
        side_panel=tab_id is not None,
    )


def _messages(user_id: UUID, presence: Presence) -> list[dict[str, JsonValue]]:
    """Every queued message of the connection."""
    messages = []
    while (message := relay.pop_message(_TENANT, user_id, presence)) is not None:
        messages.append(message)
    return messages


def _share(user_id: UUID, chat_id: UUID, presence: Presence) -> None:
    """A turn binds the chat; the extension reports the active tab."""
    _bind(user_id, chat_id, presence)
    # Skip an earlier end_grant for a chat that moved away.
    message = relay.pop_message(_TENANT, user_id, presence)
    while message is not None and message["type"] != "bind":
        message = relay.pop_message(_TENANT, user_id, presence)
    assert message is not None
    tab = GrantTab(
        id="1", title="Wiki", url="https://wiki.example/", origin="https://wiki.example"
    )
    report = GrantReport(chat_session_id=chat_id, tabs=[tab], current="1")
    assert relay.save_grant(_TENANT, user_id, presence.installation_id, report)


def _shared_chat() -> tuple[UUID, UUID, Presence]:
    """A user whose connected Chrome shares a tab with a new chat."""
    user_id, chat_id = uuid4(), uuid4()
    presence = _connect(user_id)
    _share(user_id, chat_id, presence)
    return user_id, chat_id, presence


def _browser(user_id: UUID, chat_id: UUID, response_id: int = 1) -> ChromeBrowser:
    return ChromeBrowser(
        tenant_id=_TENANT,
        user_id=user_id,
        chat_session_id=chat_id,
        response_id=response_id,
    )


def _on_command(
    user_id: UUID,
    presence: Presence,
    then: Callable[[dict[str, JsonValue]], CommandResult | None],
) -> threading.Thread:
    """Takes the first command off the connection's list, as the extension
    does, and pushes what `then` returns as its result."""

    def run() -> None:
        deadline = time.time() + 10
        while time.time() < deadline:
            message = relay.pop_message(_TENANT, user_id, presence)
            if message is not None and message["type"] == "command":
                result = then(message)
                if result is not None:
                    relay.push_result(_TENANT, str(message["command_id"]), result)
                return

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def _call_error(browser: ChromeBrowser, timeout_seconds: float = 30) -> str:
    with pytest.raises(ToolCallException) as raised:
        browser.call("act", {"action": "click"}, timeout_seconds=timeout_seconds)
    return raised.value.llm_facing_message


def test_a_command_round_trips_and_a_refusal_is_a_tool_error() -> None:
    user_id, chat_id, presence = _shared_chat()
    thread = _on_command(
        user_id,
        presence,
        lambda message: CommandResult(
            ok=True, result={"method": message["method"], "params": message["params"]}
        ),
    )
    result = _browser(user_id, chat_id).call(
        "snapshot", {"tab": "1"}, timeout_seconds=10
    )
    thread.join()
    assert result == {"method": "snapshot", "params": {"tab": "1"}}

    error = CommandError(message="The user is using this tab.")
    _on_command(user_id, presence, lambda _: CommandResult(ok=False, error=error))
    assert _call_error(_browser(user_id, chat_id)) == error.message


@pytest.mark.parametrize("lost_by", ["drop", "takeover"])
def test_a_lost_or_replaced_connection_gives_an_unknown_outcome_at_once(
    lost_by: str,
) -> None:
    user_id, chat_id, presence = _shared_chat()

    def lose(_message: dict[str, JsonValue]) -> None:
        if lost_by == "drop":
            relay.drop_presence(_TENANT, user_id, presence)
        else:
            _connect(user_id, presence.installation_id)

    _on_command(user_id, presence, lose)
    started = time.monotonic()
    assert _call_error(_browser(user_id, chat_id)) == relay.LOST_MESSAGE
    assert time.monotonic() - started < 10


def test_calls_need_the_chats_grant_and_a_connected_chrome() -> None:
    user_id, chat_id, presence = _shared_chat()
    assert _call_error(_browser(user_id, uuid4()), 5) == relay.NO_GRANT_MESSAGE
    assert _call_error(_browser(uuid4(), chat_id), 5) == relay.NO_GRANT_MESSAGE
    relay.drop_presence(_TENANT, user_id, presence)
    assert _call_error(_browser(user_id, chat_id), 5) == relay.NOT_CONNECTED_MESSAGE


def test_a_cancel_ends_the_wait() -> None:
    user_id, chat_id, presence = _shared_chat()
    signal = CancellationSignal()
    threading.Timer(1, signal.cancel).start()
    with cancellation_scope(signal), pytest.raises(AgentCancelled):
        _browser(user_id, chat_id).call("status", {}, timeout_seconds=30)
    # The queued command never reaches the extension.
    assert relay.pop_message(_TENANT, user_id, presence) is None


def test_a_command_past_its_deadline_is_dropped_and_the_list_expires(
    cache: CacheBackend,
) -> None:
    user_id = uuid4()
    presence = _connect(user_id)
    key = relay._commands_key(user_id, presence)
    cache.rpush(key, json.dumps({"type": "command", "deadline": time.time() - 1}))
    assert relay.pop_message(_TENANT, user_id, presence) is None
    if isinstance(cache, PostgresCacheBackend):
        return  # Postgres list items expire one by one on their own.
    _bind(user_id, uuid4(), presence)
    assert 0 < cache.ttl(key) <= relay.REQUEST_SECONDS


def test_a_newer_connection_takes_the_installation_over() -> None:
    user_id = uuid4()
    first = _connect(user_id)
    newer = _connect(user_id, first.installation_id)
    assert not relay.owns_presence(_TENANT, user_id, first)
    assert not relay.renew_presence(_TENANT, user_id, first)
    assert relay.renew_presence(_TENANT, user_id, newer)
    # Messages go to the newer connection only.
    _bind(user_id, uuid4(), newer, tab_id=None)
    assert relay.pop_message(_TENANT, user_id, first) is None
    assert [m["type"] for m in _messages(user_id, newer)] == ["bind"]
    # The old connection's close leaves the newer presence alone.
    relay.drop_presence(_TENANT, user_id, first)
    assert relay.owns_presence(_TENANT, user_id, newer)
    assert relay.connected_installations(_TENANT, user_id) == [newer]
    # A lapsed presence goes to the first connection that renews it.
    relay.drop_presence(_TENANT, user_id, newer)
    assert relay.renew_presence(_TENANT, user_id, first)


def test_a_ping_keeps_the_installation_listed(cache: CacheBackend) -> None:
    user_id = uuid4()
    presence = _connect(user_id)
    # The list lapsed (it lives a day); the live socket's ping restores it.
    cache.set_remove(
        relay._key("installations", user_id), str(presence.installation_id)
    )
    assert relay.connected_installations(_TENANT, user_id) == []
    assert relay.renew_presence(_TENANT, user_id, presence)
    assert relay.connected_installations(_TENANT, user_id) == [presence]


def test_a_bind_stores_the_grant_and_tells_the_extension() -> None:
    user_id, chat_id = uuid4(), uuid4()
    presence = _connect(user_id)
    _bind(user_id, chat_id, presence)
    grant = relay.load_grant(_TENANT, chat_id, user_id)
    assert grant is not None
    assert grant.side_panel and grant.window_id == 7
    assert grant.current == "1" and [tab.id for tab in grant.tabs] == ["1"]
    [message] = _messages(user_id, presence)
    assert message["type"] == "bind"
    assert message["chat_session_id"] == str(chat_id)
    assert message["window_id"] == 7 and message["tab_id"] == 1
    assert message["side_panel"] is True


def test_a_main_chat_bind_starts_without_a_tab() -> None:
    user_id, chat_id = uuid4(), uuid4()
    presence = _connect(user_id)
    _bind(user_id, chat_id, presence, tab_id=None)
    grant = relay.load_grant(_TENANT, chat_id, user_id)
    assert grant is not None and grant.tabs == [] and grant.current is None
    # An empty report does not end the grant.
    empty = GrantReport(chat_session_id=chat_id, tabs=[], current=None)
    assert relay.save_grant(_TENANT, user_id, presence.installation_id, empty)


def test_a_rebind_of_the_same_chat_keeps_its_tabs_and_sites() -> None:
    user_id, chat_id, presence = _shared_chat()
    _browser(user_id, chat_id)._record_once("https://once.example")
    _bind(user_id, chat_id, presence, tab_id=None)
    grant = relay.load_grant(_TENANT, chat_id, user_id)
    assert grant is not None
    assert grant.tabs[0].origin == "https://wiki.example"
    assert grant.once_origins == ["https://once.example"]
    assert not grant.side_panel


def test_a_bind_of_another_chat_ends_the_installations_old_grant() -> None:
    user_id, chat_x, chat_y = uuid4(), uuid4(), uuid4()
    presence = _connect(user_id)
    _bind(user_id, chat_x, presence)
    _bind(user_id, chat_y, presence)
    assert relay.load_grant(_TENANT, chat_x, user_id) is None
    assert relay.load_grant(_TENANT, chat_y, user_id) is not None
    # The old chat's end is not sent; the extension replaces its grant.
    assert [m["type"] for m in _messages(user_id, presence)] == ["bind", "bind"]


def test_a_chat_that_moved_keeps_its_grant() -> None:
    """Chat X moves from installation A to B, which tells A. A's next share
    and A's late stop of X leave X's grant with B alone."""
    user_id, chat_x, chat_y = uuid4(), uuid4(), uuid4()
    work, home = _connect(user_id), _connect(user_id)
    _bind(user_id, chat_x, work)
    _bind(user_id, chat_x, home)
    assert [m["type"] for m in _messages(user_id, work)] == ["bind", "end_grant"]
    _share(user_id, chat_y, work)
    relay.end_grant(
        _TENANT, user_id, chat_x, notify=False, installation_id=work.installation_id
    )
    grant = relay.load_grant(_TENANT, chat_x, user_id)
    assert grant is not None and grant.installation_id == home.installation_id
    assert relay.load_grant(_TENANT, chat_y, user_id) is not None
    relay.end_grant(
        _TENANT, user_id, chat_x, notify=False, installation_id=home.installation_id
    )
    assert relay.load_grant(_TENANT, chat_x, user_id) is None


def test_a_tab_report_only_updates_the_holders_grant() -> None:
    user_id, chat_id, presence = _shared_chat()
    report = GrantReport(
        chat_session_id=chat_id,
        tabs=[GrantTab(id="2", origin="https://b.example")],
        current="2",
    )
    other = _connect(user_id)
    assert relay.save_grant(_TENANT, user_id, other.installation_id, report) is None
    saved = relay.save_grant(_TENANT, user_id, presence.installation_id, report)
    assert saved is not None and saved.current == "2"
    nobody = report.model_copy(update={"chat_session_id": uuid4()})
    assert relay.save_grant(_TENANT, user_id, presence.installation_id, nobody) is None


def test_a_new_site_asks_for_approval() -> None:
    user_id, chat_id, _presence = _shared_chat()
    details = _browser(user_id, chat_id).site_approval(
        "open", {"url": "Docs.Example.com/page"}
    )
    assert details is not None
    assert details.action_id == "onyx:chrome.site:https://docs.example.com"
    assert details.payload == {"site": "https://docs.example.com"}
    assert details.display_name == "Use docs.example.com in your Chrome"


def test_a_tab_action_uses_the_origin_the_tab_reported() -> None:
    user_id, chat_id, _presence = _shared_chat()
    browser = _browser(user_id, chat_id)
    # The reported tab is on a site that nobody approved.
    assert browser.site_approval("act", {"tab": "1", "action": "click"}) is not None
    assert browser.site_approval("act", {"action": "click"}) is not None
    browser._record_once("https://wiki.example")
    assert browser.site_approval("act", {"tab": "1", "action": "click"}) is None


def test_an_unknown_origin_needs_no_approval() -> None:
    user_id, chat_id, _presence = _shared_chat()
    browser = _browser(user_id, chat_id)
    assert browser.site_approval("act", {"tab": "9", "action": "click"}) is None
    assert browser.site_approval("open", {"url": "ftp://files.example"}) is None
    # A status call reads no page, so it never asks.
    assert browser.site_approval("status", {}) is None
    assert (
        _browser(user_id, uuid4()).site_approval("open", {"url": "a.example"}) is None
    )


def test_an_origin_drops_the_default_port() -> None:
    assert relay.normalize_origin("https://a.example:443/x") == "https://a.example"
    assert relay.normalize_origin("http://a.example:80") == "http://a.example"
    assert relay.normalize_origin("http://a.example:8080") == "http://a.example:8080"


def test_a_call_approves_its_site_once_for_its_response_only() -> None:
    user_id, chat_id, presence = _shared_chat()
    seen: list[dict[str, JsonValue]] = []

    def answer(message: dict[str, JsonValue]) -> CommandResult:
        seen.append(message)
        return CommandResult(ok=True, result={})

    thread = _on_command(user_id, presence, answer)
    params: dict[str, JsonValue] = {"url": "https://new.example/x"}
    browser = _browser(user_id, chat_id, response_id=3)
    assert browser.site_approval("navigate", params) is not None
    browser.call("navigate", params, timeout_seconds=10)
    thread.join()
    assert seen[0]["origins"] == ["https://new.example"]
    assert browser.site_approval("navigate", params) is None
    # A later response asks again and starts the list again.
    browser_next = _browser(user_id, chat_id, response_id=4)
    assert browser_next.site_approval("navigate", params) is not None
    browser_next._record_once("https://other.example")
    grant = relay.load_grant(_TENANT, chat_id, user_id)
    assert grant is not None and grant.once_origins == ["https://other.example"]


def test_a_site_approved_for_the_chat_asks_no_more_in_later_turns(
    db_session: Session, make_test_user: MakeTestUser
) -> None:
    user = make_test_user("chrome_site_grant")
    chat_session = ChatSession(
        id=uuid4(), user_id=user.id, persona_id=DEFAULT_PERSONA_ID, description="c"
    )
    db_session.add(chat_session)
    db_session.flush()
    response = ChatMessage(
        chat_session_id=chat_session.id,
        message="",
        token_count=0,
        message_type=MessageType.ASSISTANT,
    )
    db_session.add(response)
    db_session.flush()
    _share(user.id, chat_session.id, _connect(user.id))
    first = _browser(user.id, chat_session.id, response_id=response.id)
    details = first.site_approval("open", {"url": "https://docs.example/a"})
    assert details is not None and details.action_id is not None
    # The card's "Approve for this chat" saves a session grant for its key.
    approval_id = create_approval_request__no_commit(
        db_session,
        chat_session_id=chat_session.id,
        chat_message_id=response.id,
        integration_id=None,
        action_id=details.action_id,
        tool_call_id="call",
        tool_name="browser_open",
        display_name=details.display_name,
        arguments={},
    )
    record_approval_decision__no_commit(
        db_session,
        db_session.get_one(ApprovalRequest, approval_id),
        ApprovalDecision.APPROVED,
        ApprovalDecidedVia.SESSION_GRANT,
    )
    db_session.commit()
    try:
        later = _browser(user.id, chat_session.id, response_id=response.id + 1)
        assert later.site_approval("open", {"url": "https://docs.example/b"}) is None
        assert later.site_approval("open", {"url": "https://other.example"}) is not None
    finally:
        delete_messages_and_files_from_chat_session(chat_session.id, db_session)


@pytest.mark.parametrize("kind", ["frame", "pointer"])
def test_a_preview_report_needs_a_viewer_and_the_holder(kind: str) -> None:
    user_id, chat_id, presence = _shared_chat()
    other = _connect(user_id)
    report = (
        FrameReport(
            chat_session_id=chat_id, tab_id="1", width=800, height=600, data="AAAA"
        )
        if kind == "frame"
        else PointerReport(
            chat_session_id=chat_id, tab_id="1", phase="click", x=10, y=20
        )
    )
    load = relay.load_frame if kind == "frame" else relay.load_pointer

    # No viewer yet.
    relay.save_preview(_TENANT, user_id, presence.installation_id, report)
    assert load(_TENANT, chat_id) is None
    relay.mark_viewer(_TENANT, chat_id)
    # Not the installation that holds the grant.
    relay.save_preview(_TENANT, user_id, other.installation_id, report)
    assert load(_TENANT, chat_id) is None
    relay.save_preview(_TENANT, user_id, presence.installation_id, report)
    saved = load(_TENANT, chat_id)
    assert saved is not None and saved.seq > 0
    assert saved.model_dump(exclude={"seq"}) == report.model_dump(exclude={"seq"})
    # Stop clears the preview, so a new viewer sees no old page.
    relay.end_grant(_TENANT, user_id, chat_id, notify=False)
    assert load(_TENANT, chat_id) is None


def test_a_screencast_shows_an_approve_once_site_only_while_its_response_runs(
    cache: CacheBackend,
) -> None:
    user_id, chat_id, presence = _shared_chat()
    response_id = secrets.randbelow(10**9) + 10**9
    _browser(user_id, chat_id, response_id=response_id)._record_once(
        "https://once.example"
    )

    def preview_origins() -> JsonValue:
        relay.request_screencast(_TENANT, user_id, chat_id)
        [message] = _messages(user_id, presence)
        assert message["type"] == "screencast"
        assert message["chat_session_id"] == str(chat_id)
        return message["origins"]

    owner_key = f"{RESPONSE_OWNER_KEY_PREFIX}{response_id}"
    cache.set(owner_key, "owner", ex=60)
    try:
        assert preview_origins() == ["https://once.example"]
    finally:
        cache.delete(owner_key)
    # The response ended: the site left the preview with it.
    assert preview_origins() == []
    # A chat without a grant sends nothing.
    relay.request_screencast(_TENANT, user_id, uuid4())
    assert relay.pop_message(_TENANT, user_id, presence) is None
