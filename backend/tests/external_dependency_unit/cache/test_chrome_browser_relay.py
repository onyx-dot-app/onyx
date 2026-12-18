"""The relay between a chat turn and the user's Chrome
(onyx/browser_extension/relay.py), on both cache backends, with the
extension's side played by a thread."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy.orm import Session

from onyx.browser_extension import relay
from onyx.browser_extension.models import (
    CommandError,
    CommandResult,
    GrantReport,
    GrantTab,
    Presence,
)
from onyx.browser_extension.relay import ChromeBrowser
from onyx.cache.interface import CacheBackend
from onyx.cache.postgres_backend import PostgresCacheBackend
from onyx.configs.constants import DEFAULT_PERSONA_ID, MessageType
from onyx.db.approval_request import (
    create_approval_request__no_commit,
    record_approval_decision__no_commit,
)
from onyx.db.chat import delete_messages_and_files_from_chat_session
from onyx.db.enums import ApprovalDecidedVia, ApprovalDecision
from onyx.db.models import ApprovalRequest, ChatMessage, ChatSession
from onyx.llm.cancellation import AgentCancelled, CancellationSignal, cancellation_scope
from onyx.tools.models import ToolApprovalScope, ToolCallException
from tests.external_dependency_unit.conftest import MakeTestUser

_TENANT = "public"


@pytest.fixture(autouse=True)
def _use_cache(cache: CacheBackend, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay, "_cache", lambda _tenant_id: cache)


# Command workers stop and join at each test's end, before the cache patch goes.
_stop_workers = threading.Event()
_workers: list[threading.Thread] = []


@pytest.fixture(autouse=True)
def _join_workers(_use_cache: None) -> Iterator[None]:
    _stop_workers.clear()
    yield
    _stop_workers.set()
    for worker in _workers:
        worker.join(timeout=5)
    _workers.clear()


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
        while time.time() < deadline and not _stop_workers.is_set():
            message = relay.pop_message(_TENANT, user_id, presence)
            if message is not None and message["type"] == "command":
                result = then(message)
                if result is not None:
                    relay.push_result(_TENANT, str(message["command_id"]), result)
                return

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    _workers.append(thread)
    return thread


def _call_error(browser: ChromeBrowser, timeout_seconds: float = 30) -> str:
    with pytest.raises(ToolCallException) as raised:
        browser.call(
            "act", {"action": "click"}, timeout_seconds=timeout_seconds, call_key="call"
        )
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
        "snapshot", {"tab": "1"}, timeout_seconds=10, call_key="call"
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
    # Another user has no Chrome connected
    assert _call_error(_browser(uuid4(), chat_id), 5) == relay.NOT_CONNECTED_MESSAGE
    relay.drop_presence(_TENANT, user_id, presence)
    assert _call_error(_browser(user_id, chat_id), 5) == relay.NOT_CONNECTED_MESSAGE
    # A chat with no grant and no connected Chrome: the agent asks to connect
    assert _call_error(_browser(user_id, uuid4()), 5) == relay.NOT_CONNECTED_MESSAGE


def test_a_cancel_ends_the_wait() -> None:
    user_id, chat_id, presence = _shared_chat()
    signal = CancellationSignal()
    threading.Timer(1, signal.cancel).start()
    with cancellation_scope(signal), pytest.raises(AgentCancelled):
        _browser(user_id, chat_id).call(
            "status", {}, timeout_seconds=30, call_key="call"
        )
    # The queued command never reaches the extension.
    assert relay.pop_message(_TENANT, user_id, presence) is None


def test_a_command_past_its_deadline_is_dropped_and_the_list_expires(
    cache: CacheBackend,
) -> None:
    user_id = uuid4()
    presence = _connect(user_id)
    key = relay.commands_key(user_id, presence)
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
    cache.set_remove(relay.installations_key(user_id), str(presence.installation_id))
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


def test_a_rebind_that_keeps_the_expiry_does_not_extend_the_access() -> None:
    user_id, chat_id, presence = _shared_chat()
    before = relay.load_grant(_TENANT, chat_id, user_id)
    assert before is not None
    relay.bind_chat(
        _TENANT,
        user_id,
        chat_id,
        presence,
        chat_title="Chat",
        window_id=None,
        tab_id=None,
        side_panel=False,
        keep_expiry=True,
    )
    after = relay.load_grant(_TENANT, chat_id, user_id)
    assert after is not None and after.expires_at == before.expires_at


def test_a_restore_of_an_ended_grant_starts_no_new_grant() -> None:
    """A turn that restores a grant which ended meanwhile does not get a new
    eight-hour grant."""
    user_id, chat_id = uuid4(), uuid4()
    presence = _connect(user_id)
    restored = relay.bind_chat(
        _TENANT,
        user_id,
        chat_id,
        presence,
        chat_title="Chat",
        keep_expiry=True,
    )
    assert restored is None
    assert relay.load_grant(_TENANT, chat_id, user_id) is None


def test_another_users_stop_does_not_end_the_owners_access() -> None:
    owner, other, chat_id = uuid4(), uuid4(), uuid4()
    read_at = time.time()
    relay.end_grant(_TENANT, other, chat_id, notify=False)
    assert not relay.revoked_since(_TENANT, owner, chat_id, read_at)
    relay.end_grant(_TENANT, owner, chat_id, notify=False)
    assert relay.revoked_since(_TENANT, owner, chat_id, read_at)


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


def test_a_late_stop_reports_whether_to_turn_the_switch_off() -> None:
    """A stop sent after the grant expired still turns the switch off; a
    stop from an installation that lost the chat does not."""
    user_id, chat_id = uuid4(), uuid4()
    work, home = _connect(user_id), _connect(user_id)
    assert relay.end_grant(
        _TENANT, user_id, chat_id, notify=False, installation_id=work.installation_id
    )
    _bind(user_id, chat_id, work)
    _bind(user_id, chat_id, home)
    assert not relay.end_grant(
        _TENANT, user_id, chat_id, notify=False, installation_id=work.installation_id
    )
    assert relay.load_grant(_TENANT, chat_id, user_id) is not None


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
        "open", {"url": "Docs.Example.com/page"}, call_key="call"
    )
    assert details is not None
    assert details.builtin_action == "onyx:chrome.site:https://docs.example.com"
    assert details.payload == {"site": "https://docs.example.com"}
    assert details.display_name == "Use docs.example.com in your Chrome"


def test_a_tab_action_uses_the_origin_the_tab_reported() -> None:
    user_id, chat_id, _presence = _shared_chat()
    browser = _browser(user_id, chat_id)
    # The reported tab is on a site that nobody approved.
    assert (
        browser.site_approval("act", {"tab": "1", "action": "click"}, call_key="call")
        is not None
    )
    assert (
        browser.site_approval("act", {"action": "click"}, call_key="call") is not None
    )
    browser._record_once("https://wiki.example")
    assert (
        browser.site_approval("act", {"tab": "1", "action": "click"}, call_key="call")
        is None
    )


def test_an_unknown_origin_needs_no_approval() -> None:
    user_id, chat_id, _presence = _shared_chat()
    browser = _browser(user_id, chat_id)
    assert (
        browser.site_approval("act", {"tab": "9", "action": "click"}, call_key="call")
        is None
    )
    assert (
        browser.site_approval("open", {"url": "ftp://files.example"}, call_key="call")
        is None
    )
    # A status call reads no page, so it never asks.
    assert browser.site_approval("status", {}, call_key="call") is None
    assert (
        _browser(user_id, uuid4()).site_approval(
            "open", {"url": "a.example"}, call_key="call"
        )
        is None
    )


def test_an_origin_drops_the_default_port() -> None:
    assert relay.normalize_origin("https://a.example:443/x") == "https://a.example"
    assert relay.normalize_origin("http://a.example:80") == "http://a.example"
    assert relay.normalize_origin("http://a.example:8080") == "http://a.example:8080"
    # An IPv6 host keeps its brackets, as in Chrome's origin
    assert relay.normalize_origin("http://[::1]:3000/x") == "http://[::1]:3000"
    # A Unicode host takes its ASCII form, as Chrome reports it
    assert relay.normalize_origin("https://bücher.example/") == (
        "https://xn--bcher-kva.example"
    )


def test_a_call_approves_its_site_once_for_its_response_only() -> None:
    user_id, chat_id, presence = _shared_chat()
    seen: list[dict[str, JsonValue]] = []

    def answer(message: dict[str, JsonValue]) -> CommandResult:
        seen.append(message)
        return CommandResult(ok=True, result={})

    thread = _on_command(user_id, presence, answer)
    params: dict[str, JsonValue] = {"url": "https://new.example/x"}
    browser = _browser(user_id, chat_id, response_id=3)
    assert browser.site_approval("navigate", params, call_key="call") is not None
    browser.call("navigate", params, timeout_seconds=10, call_key="call")
    thread.join()
    assert seen[0]["origins"] == ["https://new.example"]
    assert browser.site_approval("navigate", params, call_key="call") is None
    # A later response asks again and starts the list again.
    browser_next = _browser(user_id, chat_id, response_id=4)
    assert browser_next.site_approval("navigate", params, call_key="call") is not None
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
    details = first.site_approval(
        "open", {"url": "https://docs.example/a"}, call_key="call"
    )
    assert details is not None and details.builtin_action is not None
    # The card's "Approve for this chat" saves a session grant for its key.
    approval_id = create_approval_request__no_commit(
        db_session,
        chat_session_id=chat_session.id,
        chat_message_id=response.id,
        scope=ToolApprovalScope(builtin_action=details.builtin_action),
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
        assert (
            later.site_approval(
                "open", {"url": "https://docs.example/b"}, call_key="call"
            )
            is None
        )
        assert (
            later.site_approval(
                "open", {"url": "https://other.example"}, call_key="call"
            )
            is not None
        )
    finally:
        delete_messages_and_files_from_chat_session(chat_session.id, db_session)


def test_a_tab_report_after_a_bind_of_another_chat_stores_nothing(
    cache: CacheBackend,
) -> None:
    """A report that read the grant before another chat's bind took the
    installation must not bring the dropped grant back."""
    user_id, chat_id, presence = _shared_chat()
    cache.set(
        relay.installation_grant_key(user_id, presence.installation_id),
        str(uuid4()),
    )
    report = GrantReport(chat_session_id=chat_id, tabs=[], current=None)
    assert relay.save_grant(_TENANT, user_id, presence.installation_id, report) is None
    grant = relay.load_grant(_TENANT, chat_id, user_id)
    assert grant is not None and grant.current == "1"


def test_a_tab_that_moved_during_the_approval_asks_again() -> None:
    user_id, chat_id, presence = _shared_chat()
    browser = _browser(user_id, chat_id)
    assert (
        browser.site_approval("act", {"action": "click"}, call_key="call") is not None
    )
    # The tab moves to another site while the approval waits.
    tab = GrantTab(
        id="1",
        title="Other",
        url="https://other.example/",
        origin="https://other.example",
    )
    report = GrantReport(chat_session_id=chat_id, tabs=[tab], current="1")
    assert relay.save_grant(_TENANT, user_id, presence.installation_id, report)
    assert "moved to other.example" in _call_error(browser)


def test_a_bind_keeps_the_grant_in_its_tab_limit() -> None:
    user_id, chat_id = uuid4(), uuid4()
    presence = _connect(user_id)
    for tab_id in range(1, relay.MAX_GRANT_TABS + 3):
        _bind(user_id, chat_id, presence, tab_id=tab_id)
    grant = relay.load_grant(_TENANT, chat_id, user_id)
    assert grant is not None
    assert len(grant.tabs) == relay.MAX_GRANT_TABS
    assert grant.tabs[-1].id == str(relay.MAX_GRANT_TABS + 2)
