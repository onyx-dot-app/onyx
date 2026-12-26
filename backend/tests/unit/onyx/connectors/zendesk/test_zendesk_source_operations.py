from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from requests.exceptions import HTTPError

from onyx.configs.constants import DocumentSource
from onyx.connectors.credentials_provider import OnyxStaticCredentialsProvider
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.zendesk.connector import ZendeskConnector
from onyx.connectors.zendesk.source_operations import (
    ZendeskRequestError,
    ZendeskSourceOperations,
    subdomain_from_credential,
)
from tests.unit.onyx.connectors.utils import load_everything_from_checkpoint_connector
from tests.unit.onyx.connectors.zendesk.utils import (
    CREDENTIALS,
    set_request_function,
)


def _response(status_code: int, payload: Any) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.headers = {}
    response.json.return_value = payload
    if status_code >= 400:
        response.raise_for_status.side_effect = HTTPError(response=response)
    return response


def _gateway() -> ZendeskSourceOperations:
    return ZendeskSourceOperations(
        credentials_provider=OnyxStaticCredentialsProvider(
            None, DocumentSource.ZENDESK.value, CREDENTIALS
        )
    )


@pytest.mark.parametrize(
    "value",
    [
        "acme",
        "acme.zendesk.com",
        "https://acme.zendesk.com",
        "http://acme.zendesk.com/",
        "https://www.acme.zendesk.com/hc/en-us",
    ],
)
def test_subdomain_from_credential(value: str) -> None:
    assert subdomain_from_credential(value) == "acme"


def test_client_errors_are_not_retried() -> None:
    with patch(
        "onyx.connectors.zendesk.source_operations.requests.Session.get",
        return_value=_response(401, {"error": "Couldn't authenticate you"}),
    ) as get:
        with pytest.raises(CredentialExpiredError):
            _gateway().get_me()
    assert get.call_count == 1


def test_server_errors_are_retried() -> None:
    with (
        patch(
            "onyx.connectors.zendesk.source_operations.requests.Session.get",
            side_effect=[_response(503, {}), _response(200, {"user": {"id": 1}})],
        ) as get,
        patch("time.sleep"),
    ):
        assert _gateway().get_me().id == 1
    assert get.call_count == 2


def test_anonymous_user_is_a_credential_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector = ZendeskConnector()
    set_request_function(
        monkeypatch, connector, lambda _endpoint, _params: {"user": {"id": None}}
    )
    with pytest.raises(CredentialExpiredError):
        connector.ops.get_me()


@pytest.mark.parametrize(
    "content_type, endpoint",
    [("articles", "help_center/articles"), ("tickets", "incremental/tickets.json")],
)
def test_validate_connector_settings_probes_the_content_type(
    monkeypatch: pytest.MonkeyPatch, content_type: str, endpoint: str
) -> None:
    make_request = MagicMock(
        return_value={
            "articles": [],
            "tickets": [],
            "meta": {"has_more": False},
            "end_time": 1,
            "end_of_stream": True,
        }
    )
    connector = ZendeskConnector(content_type=content_type)
    set_request_function(monkeypatch, connector, make_request)
    connector.validate_connector_settings()
    assert [c.args[0] for c in make_request.call_args_list] == [endpoint]


def test_ticket_comments_follow_the_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [
        {"comments": [{"id": 1}], "meta": {"has_more": True, "after_cursor": "c1"}},
        {"comments": [{"id": 2}], "meta": {"has_more": False}},
    ]
    make_request = MagicMock(side_effect=pages)
    connector = ZendeskConnector(content_type="tickets")
    set_request_function(monkeypatch, connector, make_request)

    comments = connector.ops.list_ticket_comments(ticket_id=5)

    assert [comment["id"] for comment in comments] == [1, 2]
    second_params = make_request.call_args_list[1].args[1]
    assert second_params["page[after]"] == "c1"


def test_a_cursor_that_does_not_advance_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    page = {"comments": [{"id": 1}], "meta": {"has_more": True, "after_cursor": "c1"}}
    connector = ZendeskConnector(content_type="tickets")
    set_request_function(monkeypatch, connector, MagicMock(return_value=page))

    with pytest.raises(ZendeskRequestError):
        connector.ops.list_ticket_comments(ticket_id=5)


def test_ticket_indexing_reads_no_content_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Support-only account has no Help Center to read content tags from."""
    make_request = MagicMock(
        return_value={"tickets": [], "end_of_stream": True, "end_time": 1}
    )
    connector = ZendeskConnector(content_type="tickets")
    set_request_function(monkeypatch, connector, make_request)

    load_everything_from_checkpoint_connector(connector, 0, 2_000_000_000)

    assert all(
        c.args[0] == "incremental/tickets.json" for c in make_request.call_args_list
    )


def test_article_indexing_fails_on_a_cursor_that_does_not_advance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = {
        None: {"articles": [], "meta": {"has_more": True, "after_cursor": "c1"}},
        "c1": {"articles": [], "meta": {"has_more": True, "after_cursor": "c1"}},
    }

    def make_request(endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        if endpoint == "guide/content_tags":
            return {"records": [], "meta": {"has_more": False}}
        return pages[params.get("page[after]")]

    connector = ZendeskConnector(content_type="articles")
    set_request_function(monkeypatch, connector, make_request)

    with pytest.raises(ZendeskRequestError):
        load_everything_from_checkpoint_connector(connector, 0, 2_000_000_000)


def test_an_inactive_support_product_is_a_validation_error() -> None:
    """Permanent, so not retried, and reported as a validation error."""
    with patch(
        "onyx.connectors.zendesk.source_operations.requests.Session.get",
        return_value=_response(403, {"error": "SupportProductInactive"}),
    ) as get:
        connector = ZendeskConnector(content_type="tickets")
        connector.load_credentials(CREDENTIALS)
        with pytest.raises(ConnectorValidationError, match="not active"):
            connector.validate_connector_settings()
    assert get.call_count == 1


def test_a_non_json_403_is_a_permission_error() -> None:
    response = _response(403, {})
    response.json.side_effect = ValueError("not json")
    with patch(
        "onyx.connectors.zendesk.source_operations.requests.Session.get",
        return_value=response,
    ) as get:
        with pytest.raises(InsufficientPermissionsError):
            _gateway().get_me()
    assert get.call_count == 1


@pytest.mark.parametrize("status_code", [404, 403])
def test_get_user_returns_none_when_zendesk_refuses(status_code: int) -> None:
    with patch(
        "onyx.connectors.zendesk.source_operations.requests.Session.get",
        return_value=_response(status_code, {}),
    ):
        assert _gateway().get_user(user_id=5) is None


def test_get_user_raises_when_zendesk_is_unreachable() -> None:
    import requests

    with (
        patch(
            "onyx.connectors.zendesk.source_operations.requests.Session.get",
            side_effect=requests.exceptions.ConnectionError("down"),
        ),
        patch("time.sleep"),
    ):
        with pytest.raises(ZendeskRequestError):
            _gateway().get_user(user_id=5)


def test_a_listing_past_the_limit_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import onyx.connectors.zendesk.source_operations as source_operations

    monkeypatch.setattr(source_operations, "MAX_LISTED_ITEMS", 1)
    connector = ZendeskConnector(content_type="tickets")
    set_request_function(
        monkeypatch,
        connector,
        MagicMock(
            return_value={
                "comments": [{"id": 1}, {"id": 2}],
                "meta": {"has_more": False},
            }
        ),
    )
    with pytest.raises(ZendeskRequestError, match="most a listing holds"):
        connector.ops.list_ticket_comments(ticket_id=5)


def test_validation_keeps_an_outage_out_of_validation_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector = ZendeskConnector(content_type="articles")
    set_request_function(
        monkeypatch,
        connector,
        MagicMock(side_effect=ZendeskRequestError(None, "connection refused")),
    )
    with pytest.raises(ZendeskRequestError):
        connector.validate_connector_settings()


def test_tickets_check_reads_comments_of_a_live_ticket() -> None:
    from onyx.connectors.capability_checks.models import CapabilityCheckContext
    from onyx.connectors.zendesk.capability_checks import build_zendesk_indexing_checks
    from onyx.connectors.zendesk.models import ZendeskPageResponse

    gateway = MagicMock(spec=ZendeskSourceOperations)
    gateway.get_ticket_page.return_value = ZendeskPageResponse(
        data=[{"id": 1, "status": "deleted"}, {"id": 2, "status": "open"}],
        meta={"end_time": 1},
        has_more=False,
    )
    gateway.list_ticket_comments.return_value = []
    context = CapabilityCheckContext(
        source=DocumentSource.ZENDESK,
        credential_json={},
        connector_specific_config={"content_type": "tickets"},
        source_operations=gateway,
    )
    check = next(
        c for c in build_zendesk_indexing_checks() if c.check_id == "zendesk_tickets"
    )
    assert check.run(context) is None
    gateway.list_ticket_comments.assert_called_once_with(ticket_id=2)


@pytest.mark.parametrize(
    "status_code, payload, expected",
    [
        (200, {"article": {"id": 7}}, True),
        (200, {"something": "else"}, False),
        (200, {"article": None}, False),
        (200, [1, 2], False),
        (302, {}, False),
        (403, {}, False),
    ],
)
def test_is_article_public(status_code: int, payload: Any, expected: bool) -> None:
    with patch(
        "onyx.connectors.zendesk.source_operations.requests.Session.get",
        return_value=_response(status_code, payload),
    ) as get:
        assert _gateway().is_article_public(article_id=7, locale="en-us") is expected
    assert get.call_args.kwargs["allow_redirects"] is False


def test_is_article_public_sends_no_netrc_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The probe must stay anonymous, but keep the environment's proxy and CA
    settings, so it disables only the netrc lookup."""
    import requests

    sent: list[requests.PreparedRequest] = []

    def send(
        _self: requests.Session, request: requests.PreparedRequest, **_kwargs: Any
    ) -> MagicMock:
        sent.append(request)
        return _response(403, {})

    monkeypatch.setattr(
        requests.sessions, "get_netrc_auth", lambda *_a, **_k: ("user", "secret")
    )
    monkeypatch.setattr(requests.Session, "send", send)
    assert _gateway().is_article_public(article_id=7, locale="en-us") is False
    assert "Authorization" not in sent[0].headers


def test_the_anonymous_probe_reads_the_localized_article() -> None:
    with patch(
        "onyx.connectors.zendesk.source_operations.requests.Session.get",
        return_value=_response(200, {"article": {"id": 7}}),
    ) as get:
        _gateway().is_article_public(article_id=7, locale="en-us")
    assert get.call_args.args[0].endswith("/help_center/en-us/articles/7")


def test_a_listing_page_without_its_items_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector = ZendeskConnector()
    set_request_function(
        monkeypatch, connector, MagicMock(return_value={"meta": {"has_more": False}})
    )
    with pytest.raises(ZendeskRequestError):
        next(connector.ops.iterate_group_memberships())


@pytest.mark.parametrize(
    "answer",
    [
        InsufficientPermissionsError("plan has no custom roles"),
        ZendeskRequestError(404, "not found"),
    ],
)
def test_custom_roles_are_none_on_plans_without_them(
    monkeypatch: pytest.MonkeyPatch, answer: Exception
) -> None:
    connector = ZendeskConnector()
    set_request_function(monkeypatch, connector, MagicMock(side_effect=answer))
    assert connector.ops.list_custom_roles() is None


def test_a_custom_role_without_configuration_grants_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector = ZendeskConnector()
    set_request_function(
        monkeypatch,
        connector,
        MagicMock(return_value={"custom_roles": [{"id": 1, "configuration": None}]}),
    )
    roles = connector.ops.list_custom_roles()
    assert roles is not None
    assert roles[0].ticket_access is None


@pytest.mark.parametrize(
    "answer",
    [
        InsufficientPermissionsError("not on this plan"),
        ZendeskRequestError(404, "not found"),
    ],
)
def test_no_brand_memberships_on_plans_without_them(
    monkeypatch: pytest.MonkeyPatch, answer: Exception
) -> None:
    connector = ZendeskConnector()
    set_request_function(monkeypatch, connector, MagicMock(side_effect=answer))
    assert list(connector.ops.iterate_brand_memberships()) == []


def test_a_failure_after_the_first_brand_membership_page_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A partial listing would drop agents from their brands without an error."""
    connector = ZendeskConnector()
    set_request_function(
        monkeypatch,
        connector,
        MagicMock(
            side_effect=[
                {
                    "brand_agents": [{"user_id": 1, "brand_id": 2}],
                    "meta": {"has_more": True, "after_cursor": "next"},
                },
                InsufficientPermissionsError("lost access"),
            ]
        ),
    )
    with pytest.raises(InsufficientPermissionsError):
        list(connector.ops.iterate_brand_memberships())


def _two_brand_membership_pages() -> MagicMock:
    def make_request(endpoint: str, _params: dict[str, Any]) -> dict[str, Any]:
        if endpoint == "brands":
            return {"brands": [{"id": 1}, {"id": 2}], "meta": {"has_more": False}}
        if endpoint == "brand_agents" and not _params.get("page[after]"):
            return {
                "brand_agents": [{"user_id": 7, "brand_id": 1}],
                "meta": {"has_more": True, "after_cursor": "next"},
            }
        if endpoint == "brand_agents":
            return {
                "brand_agents": [{"user_id": 8, "brand_id": 2}],
                "meta": {"has_more": False},
            }
        return {"tickets": [], "end_of_stream": True, "end_time": 0}

    return MagicMock(side_effect=make_request)


def test_slim_perm_sync_reports_progress_per_brand_membership_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A long membership read at a low rate limit must not look stalled."""
    connector = ZendeskConnector(content_type="tickets")
    set_request_function(monkeypatch, connector, _two_brand_membership_pages())
    callback = MagicMock()
    callback.should_stop.return_value = False
    list(connector.retrieve_all_slim_docs_perm_sync(callback=callback))
    assert (
        callback.progress.call_args_list.count((("zendesk_brand_memberships", 1),)) == 2
    )


def test_a_stop_during_the_brand_membership_read_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connector = ZendeskConnector(content_type="tickets")
    make_request = _two_brand_membership_pages()
    set_request_function(monkeypatch, connector, make_request)
    callback = MagicMock()
    callback.should_stop.return_value = True
    with pytest.raises(RuntimeError, match="stop signal"):
        list(connector.retrieve_all_slim_docs_perm_sync(callback=callback))
    # Stops after the first page, not after the whole listing.
    assert [c.args[0] for c in make_request.call_args_list].count("brand_agents") == 1
