"""Unit tests for the EE audit-event subsystem (``ee.onyx.utils.audit``).

These cover the invariants the subsystem must never violate: a stable
OCSF-shaped schema, never logging a secret, never raising on missing context,
and Redis-backed dedup that degrades safely when Redis is unavailable.
"""

import io
import json
import logging
from collections.abc import Generator
from typing import Any, TextIO, cast
from unittest.mock import MagicMock

import pytest

from ee.onyx.utils import audit
from ee.onyx.utils import tier as tier_module
from ee.onyx.utils.audit import (
    _CATEGORY_BY_ACTION,
    _OCSF_CLASS_BY_ACTION,
    AUDIT_HANDLER_NAME,
    AUDIT_LOGGER_ROOT,
    OCSFEventClass,
    emit_audit_event,
)
from onyx.configs.constants import QueryHistoryType
from onyx.server.settings.models import Tier
from onyx.utils import audit as audit_surface
from onyx.utils.audit import (
    AuditAction,
    AuditActor,
    AuditEventCategory,
    AuditOutcome,
    actor_from_request_context,
    actor_from_user,
)
from onyx.utils.variable_functionality import global_version
from shared_configs.contextvars import (
    CURRENT_USAGE_CREDENTIAL_CONTEXTVAR,
    CURRENT_USER_ID_CONTEXTVAR,
    UsageCredentialIdentity,
)
from shared_configs.enums import UsageCredentialType
from tests.utils.audit import audit_events, use_audit_settings

pytestmark = pytest.mark.usefixtures("enterprise_audit")


def test_every_action_has_an_ocsf_class() -> None:
    # The import-time guard already enforces this, but assert it explicitly so a
    # regression is a clear test failure rather than an import error.
    for action in AuditAction:
        assert action in _OCSF_CLASS_BY_ACTION
        assert isinstance(_OCSF_CLASS_BY_ACTION[action], OCSFEventClass)


def test_reclassified_actions_keep_their_new_class() -> None:
    """These three moved off ``account_change``, which changed the child logger
    they land on. Moving them back would silently break a consumer's routing."""
    assert (
        _OCSF_CLASS_BY_ACTION[AuditAction.USER_GROUP_CHANGE]
        is OCSFEventClass.GROUP_MANAGEMENT
    )
    assert (
        _OCSF_CLASS_BY_ACTION[AuditAction.USER_ROLE_CHANGE]
        is OCSFEventClass.USER_ACCESS_MANAGEMENT
    )
    assert (
        _OCSF_CLASS_BY_ACTION[AuditAction.USER_CRAFT_ACCESS_CHANGE]
        is OCSFEventClass.USER_ACCESS_MANAGEMENT
    )


def test_class_selects_the_child_logger(caplog: pytest.LogCaptureFixture) -> None:
    """``ocsf_class`` drives the logger name, which is what makes a class routable
    without parsing the JSON body."""
    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(
            AuditAction.USER_GROUP_PERMISSION_CHANGE,
            AuditOutcome.SUCCESS,
            resource_type="user_group",
            resource_id=7,
        )

    records = [r for r in caplog.records if r.name.startswith("onyx.audit")]
    assert len(records) == 1
    assert records[0].name == "onyx.audit.group_management"


def test_emits_stable_ocsf_shaped_schema(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(
            AuditAction.LLM_PROVIDER_UPDATE,
            AuditOutcome.SUCCESS,
            actor=AuditActor(user_id="u-1", email="a@example.com", auth_type="oauth"),
            resource_type="llm_provider",
            resource_id=42,
        )

    events = audit_events(caplog)
    assert len(events) == 1
    event = events[0]

    assert set(event.keys()) == {
        "audit_schema_version",
        "ts",
        "action",
        "ocsf_class",
        "outcome",
        "tenant_id",
        "actor",
        "resource_type",
        "resource_id",
        "request_id",
        "endpoint",
        "source_ip",
        "extra",
    }
    assert event["action"] == "llm_provider.update"
    assert event["ocsf_class"] == "api_activity"
    assert event["outcome"] == "success"
    assert event["resource_type"] == "llm_provider"
    # resource_id is normalized to a string regardless of input type.
    assert event["resource_id"] == "42"
    assert event["actor"] == {
        "user_id": "u-1",
        "email": "a@example.com",
        "api_key_id": None,
        "auth_type": "oauth",
        "credential_type": None,
        "credential_id": None,
        "oauth_client_id": None,
    }
    assert event["audit_schema_version"] == "1.1"


def test_routes_to_per_class_child_logger(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(AuditAction.LOGIN, AuditOutcome.SUCCESS)

    auth_records = [r for r in caplog.records if r.name == "onyx.audit.authentication"]
    assert len(auth_records) == 1


def test_never_logs_a_secret_passed_nowhere(caplog: pytest.LogCaptureFixture) -> None:
    # The emitter only serializes the fields it is handed; a secret that is never
    # passed can never appear. Assert the rendered line for a typical event does
    # not contain anything resembling a credential value.
    secret = "sk-super-secret-value"
    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(
            AuditAction.CREDENTIAL_ACCESS,
            AuditOutcome.SUCCESS,
            actor=AuditActor(user_id="u-1"),
            resource_type="llm_provider",
            resource_id=7,
            extra={"provider": "openai"},
        )

    rendered = "\n".join(r.getMessage() for r in caplog.records)
    assert secret not in rendered


def test_never_raises_on_missing_context(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Force every context helper to blow up; emission must still succeed.
    def _boom() -> str:
        raise RuntimeError("no context")

    monkeypatch.setattr(audit, "get_optional_tenant_id", lambda: _boom())
    monkeypatch.setattr(audit, "_safe_get_request_id", lambda: _boom())
    monkeypatch.setattr(audit, "_safe_get_endpoint", lambda: _boom())
    monkeypatch.setattr(audit, "_safe_get_client_ip", lambda: _boom())

    # Must not raise.
    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(AuditAction.LOGOUT, AuditOutcome.SUCCESS)


def test_dedup_suppresses_within_window(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # First call claims the window, second is suppressed.
    seen: set[str] = set()

    def fake_should_emit(dedup_key: str, _ttl: int, _tenant_id: str | None) -> bool:
        if dedup_key in seen:
            return False
        seen.add(dedup_key)
        return True

    monkeypatch.setattr(audit, "should_emit", fake_should_emit)

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(
            AuditAction.CREDENTIAL_ACCESS, AuditOutcome.SUCCESS, dedup_key="k1"
        )
        emit_audit_event(
            AuditAction.CREDENTIAL_ACCESS, AuditOutcome.SUCCESS, dedup_key="k1"
        )

    assert len(audit_events(caplog)) == 1


def test_dedup_degrades_to_emit_when_redis_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ``should_emit`` must return True (always-emit) when the cache backend raises.
    def boom_get_client(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("redis down")

    import onyx.cache.factory as cache_factory

    monkeypatch.setattr(cache_factory, "get_cache_backend", boom_get_client)
    assert audit.should_emit("any-key", 600, "tenant-1") is True


def test_no_dedup_key_always_emits(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(AuditAction.USER_ROLE_CHANGE, AuditOutcome.SUCCESS)
        emit_audit_event(AuditAction.USER_ROLE_CHANGE, AuditOutcome.SUCCESS)

    assert len(audit_events(caplog)) == 2


def test_audit_logger_self_contained_without_root_handler() -> None:
    """Regression: events must reach the subsystem's handler even with no root
    handler (the uvicorn condition that silently dropped every api-server event).
    """
    audit_root = logging.getLogger(AUDIT_LOGGER_ROOT)

    own_handlers = [h for h in audit_root.handlers if h.name == AUDIT_HANDLER_NAME]
    assert own_handlers, "onyx.audit must attach its own handler"
    assert audit_root.propagate is False

    # Simulate uvicorn (no root handlers); capture via a temporary handler.
    buf = io.StringIO()
    capture = logging.StreamHandler(cast(TextIO, buf))
    audit_root.addHandler(capture)
    root = logging.getLogger()
    saved_root_handlers = root.handlers[:]
    root.handlers = []
    try:
        emit_audit_event(
            AuditAction.LOGIN,
            AuditOutcome.SUCCESS,
            actor=AuditActor(user_id="u-1", email="a@example.com"),
        )
    finally:
        root.handlers = saved_root_handlers
        audit_root.removeHandler(capture)

    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    assert lines, "audit event must reach onyx.audit handlers without root"
    payload = json.loads(lines[-1])
    assert payload["action"] == "auth.login"


def test_actor_from_user_none_returns_none() -> None:
    assert actor_from_user(None) is None


def test_actor_from_user_builds_actor() -> None:
    user = MagicMock(id="u-1", email="user@example.com")
    actor = actor_from_user(user, auth_type="password")
    assert actor is not None
    assert actor.user_id == "u-1"
    assert actor.email == "user@example.com"
    assert actor.auth_type == "password"


def test_actor_from_user_never_raises() -> None:
    # A user object whose ``id`` access blows up must degrade to None, not raise.
    broken = MagicMock()
    type(broken).id = property(lambda _self: (_ for _ in ()).throw(RuntimeError()))
    assert actor_from_user(broken) is None


def test_surface_forwards_to_ee(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        audit_surface.emit_audit_event(
            AuditAction.LOGOUT, AuditOutcome.SUCCESS, resource_id=7
        )

    events = audit_events(caplog)
    assert len(events) == 1
    assert events[0]["action"] == "auth.logout"
    assert events[0]["resource_id"] == "7"


def test_surface_is_a_noop_without_ee(caplog: pytest.LogCaptureFixture) -> None:
    global_version.unset_ee()

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        audit_surface.emit_audit_event(AuditAction.LOGOUT, AuditOutcome.SUCCESS)

    assert audit_events(caplog) == []


@pytest.mark.parametrize(
    ("tier", "expected_events"),
    [(Tier.ENTERPRISE, 1), (Tier.BUSINESS, 0), (Tier.COMMUNITY, 0)],
)
def test_only_the_enterprise_tier_emits(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tier: Tier,
    expected_events: int,
) -> None:
    monkeypatch.setattr(tier_module, "get_tier", lambda tenant_id=None: tier)  # noqa: ARG005

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(AuditAction.LOGOUT, AuditOutcome.SUCCESS)

    assert len(audit_events(caplog)) == expected_events


def test_a_dropped_event_claims_no_dedup_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tier_module, "get_tier", lambda tenant_id=None: Tier.BUSINESS)  # noqa: ARG005
    should_emit = MagicMock(return_value=True)
    monkeypatch.setattr(audit, "should_emit", should_emit)

    emit_audit_event(AuditAction.CREDENTIAL_ACCESS, AuditOutcome.SUCCESS, dedup_key="k")

    should_emit.assert_not_called()


def test_tier_lookup_failure_fails_open(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(tenant_id: str | None = None) -> Tier:  # noqa: ARG001
        raise RuntimeError("license cache down")

    monkeypatch.setattr(tier_module, "get_tier", boom)

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(AuditAction.LOGOUT, AuditOutcome.SUCCESS)

    assert len(audit_events(caplog)) == 1


def test_tier_is_resolved_once_per_window(monkeypatch: pytest.MonkeyPatch) -> None:
    get_tier = MagicMock(return_value=Tier.ENTERPRISE)
    monkeypatch.setattr(tier_module, "get_tier", get_tier)

    emit_audit_event(AuditAction.LOGOUT, AuditOutcome.SUCCESS)
    emit_audit_event(AuditAction.LOGOUT, AuditOutcome.SUCCESS)

    assert get_tier.call_count == 1


@pytest.fixture
def pat_request() -> Generator[str, None, None]:
    """A request authenticated by PAT 42, made by user ``requester``."""
    user_token = CURRENT_USER_ID_CONTEXTVAR.set("requester")
    credential_token = CURRENT_USAGE_CREDENTIAL_CONTEXTVAR.set(
        UsageCredentialIdentity(UsageCredentialType.PAT, "42", "ci")
    )
    try:
        yield "requester"
    finally:
        CURRENT_USAGE_CREDENTIAL_CONTEXTVAR.reset(credential_token)
        CURRENT_USER_ID_CONTEXTVAR.reset(user_token)


def test_requester_actor_carries_the_request_credential(pat_request: str) -> None:
    actor = actor_from_user(MagicMock(id=pat_request, email="a@example.com"))

    assert actor is not None
    assert actor.credential_type == "pat"
    assert actor.credential_id == "42"
    assert actor.oauth_client_id is None


def test_other_actor_does_not_get_the_request_credential(
    pat_request: str,  # noqa: ARG001
) -> None:
    actor = actor_from_user(MagicMock(id="someone-else", email="b@example.com"))

    assert actor is not None
    assert actor.credential_type is None
    assert actor.credential_id is None


def test_request_context_actor(pat_request: str) -> None:
    actor = actor_from_request_context()

    assert actor is not None
    assert actor.user_id == pat_request
    assert actor.credential_type == "pat"


def test_explicit_credential_is_kept(
    pat_request: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(
            AuditAction.LOGOUT,
            AuditOutcome.SUCCESS,
            actor=AuditActor(
                user_id=pat_request,
                credential_type="oauth_provider",
                credential_id="grant-1",
                oauth_client_id="client-1",
            ),
        )

    (event,) = audit_events(caplog)
    assert event["actor"]["credential_type"] == "oauth_provider"
    assert event["actor"]["oauth_client_id"] == "client-1"


def test_every_action_has_a_category() -> None:
    for action in AuditAction:
        assert action in _CATEGORY_BY_ACTION


def test_default_categories_keep_activity_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    use_audit_settings(monkeypatch)

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(AuditAction.CHAT_MESSAGE_SEND, AuditOutcome.SUCCESS)
        emit_audit_event(AuditAction.LOGIN, AuditOutcome.SUCCESS)

    assert [e["action"] for e in audit_events(caplog)] == ["auth.login"]


def test_an_enabled_category_emits(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    use_audit_settings(monkeypatch, categories=(AuditEventCategory.CHAT,))

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(AuditAction.CHAT_MESSAGE_SEND, AuditOutcome.SUCCESS)
        emit_audit_event(AuditAction.LOGIN, AuditOutcome.SUCCESS)

    assert [e["action"] for e in audit_events(caplog)] == ["chat.message_send"]


def test_audit_settings_changes_are_always_written(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    use_audit_settings(monkeypatch, categories=())

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(AuditAction.SECURITY_SETTINGS_CHANGE, AuditOutcome.SUCCESS)

    assert len(audit_events(caplog)) == 1


@pytest.mark.parametrize(
    ("include_query_text", "query_history_type", "expected"),
    [
        (False, QueryHistoryType.NORMAL, None),
        (True, QueryHistoryType.NORMAL, "what is our refund policy"),
        (True, QueryHistoryType.ANONYMIZED, None),
        (True, QueryHistoryType.DISABLED, None),
    ],
)
def test_query_text_follows_both_settings(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    include_query_text: bool,
    query_history_type: QueryHistoryType,
    expected: str | None,
) -> None:
    use_audit_settings(
        monkeypatch,
        categories=(AuditEventCategory.SEARCH,),
        include_query_text=include_query_text,
        query_history_type=query_history_type,
    )

    with caplog.at_level(logging.INFO, logger="onyx.audit"):
        emit_audit_event(
            AuditAction.SEARCH_QUERY,
            AuditOutcome.SUCCESS,
            extra={"retrieved_document_ids": ["d1"]},
            query_text="what is our refund policy",
        )

    (event,) = audit_events(caplog)
    assert event["extra"]["retrieved_document_ids"] == ["d1"]
    assert event["extra"].get("query_text") == expected


def test_cloud_audit_requires_a_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    from ee.onyx.utils import tier

    monkeypatch.setattr(audit, "MULTI_TENANT", True)
    monkeypatch.setattr(tier, "get_tier", lambda _: pytest.fail("No tenant to look up"))
    assert not audit.audit_enabled_for_tenant(None)
