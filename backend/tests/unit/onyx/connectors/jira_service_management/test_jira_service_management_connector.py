"""Unit tests for the Jira Service Management connector, against an in-memory
fake of the Jira and Service Desk REST APIs."""

from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
    UnexpectedValidationError,
)
from onyx.connectors.jira_service_management import connector as jsm_module
from onyx.connectors.jira_service_management.config import (
    JiraServiceManagementConnectorConfig,
)
from onyx.connectors.jira_service_management.connector import (
    JiraServiceManagementConnector,
    build_jsm_jql,
)
from onyx.connectors.models import (
    ConnectorMissingCredentialError,
    Document,
    SlimDocument,
)

BASE_URL = "https://acme.atlassian.net"

Handler = Callable[[dict[str, Any]], tuple[int, Any]]


def _response(status_code: int, payload: Any) -> MagicMock:
    response = MagicMock(spec=requests.Response)
    response.status_code = status_code
    response.ok = status_code < 400
    response.json.return_value = payload
    response.text = str(payload)
    return response


class FakeJsm:
    """Routes ``(method, path)`` to handlers and records every call."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], Handler] = {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def route(self, method: str, path: str, handler: Handler) -> None:
        self.routes[(method, path)] = handler

    def __call__(
        self,
        session: requests.Session,  # noqa: ARG002
        method: str,
        url: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,  # noqa: ARG002
    ) -> MagicMock:
        assert url.startswith(BASE_URL)
        path = url[len(BASE_URL) :]
        self.calls.append((method, path, dict(params or {})))
        handler = self.routes.get((method, path))
        if handler is None:
            return _response(404, {"errorMessages": ["not found"]})
        status, payload = handler(dict(params or {}))
        return _response(status, payload)

    def paths(self) -> list[str]:
        return [path for _, path, _ in self.calls]


@pytest.fixture(autouse=True)
def _mock_security_settings() -> Iterator[None]:
    """Unit tests must not read security settings from DB/KV. Patch the I/O
    boundary in `outbound_http` before any `load_credentials` call (including
    the credential tests, which do not use `fake`)."""
    with patch("onyx.connectors.outbound_http.get_security_settings") as settings:
        settings.return_value.ssrf_protection_level = None
        yield


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeJsm:
    fake_api = FakeJsm()
    monkeypatch.setattr(jsm_module, "_rate_limited_request", fake_api)
    return fake_api


def _connector(cloud: bool = True, **kwargs: Any) -> JiraServiceManagementConnector:
    connector = JiraServiceManagementConnector(
        jsm_base_url=BASE_URL + "/", project_key=" SUP ", **kwargs
    )
    credentials = {"jira_api_token": "token"}
    if cloud:
        credentials["jira_user_email"] = "agent@acme.com"
    connector.load_credentials(credentials)
    return connector


def _issue(key: str, updated: str = "2024-05-02T09:00:00.000+0000") -> dict[str, Any]:
    return {
        "key": key,
        "fields": {
            "summary": f"Printer on fire ({key})",
            "description": None,
            "status": {"name": "Waiting for support"},
            "priority": {"name": "High"},
            "issuetype": {"name": "[System] Incident"},
            "resolution": None,
            "reporter": {
                "displayName": "Carla Customer",
                "emailAddress": "carla@customer.io",
            },
            "assignee": {"displayName": "Alan Agent", "emailAddress": "alan@acme.com"},
            "labels": ["hardware", "office-2"],
            "created": "2024-05-01T08:30:00.000+0000",
            "updated": updated,
            "resolutiondate": None,
        },
        "renderedFields": {
            "description": "<p>The printer on <b>floor 2</b> is on fire.</p>"
        },
    }


def _request(key: str) -> dict[str, Any]:
    return {
        "issueKey": key,
        "requestType": {"id": "10", "name": "Report a hardware problem"},
        "currentStatus": {"status": "Waiting for support"},
        "_links": {"web": f"{BASE_URL}/servicedesk/customer/portal/1/{key}"},
    }


def _comment(body: str, public: bool, email: str, name: str) -> dict[str, Any]:
    return {
        "body": body,
        "public": public,
        "author": {"displayName": name, "emailAddress": email},
        "created": {"iso8601": "2024-05-01T10:00:00+0000"},
    }


COMMENTS = [
    _comment("Have you tried turning it off?", True, "alan@acme.com", "Alan Agent"),
    _comment("Customer is a VIP, escalate.", False, "alan@acme.com", "Alan Agent"),
    _comment("Automatic reply: SLA started", True, "bot@acme.com", "SLA Bot"),
]


def _route_issue_details(fake: FakeJsm, keys: list[str]) -> None:
    for key in keys:
        fake.route(
            "GET",
            f"/rest/servicedeskapi/request/{key}",
            lambda _params, key=key: (200, _request(key)),
        )

        def comments(params: dict[str, Any]) -> tuple[int, Any]:
            values = [
                c for c in COMMENTS if c["public"] or params.get("internal") == "true"
            ]
            return 200, {"values": values, "isLastPage": True}

        fake.route("GET", f"/rest/servicedeskapi/request/{key}/comment", comments)


def _all_docs(batches: Any) -> list[Document]:
    docs: list[Document] = []
    for batch in batches:
        for item in batch:
            assert isinstance(item, Document)
            docs.append(item)
    return docs


# ----------------------------------------------------------------------- JQL


def test_build_jsm_jql_with_and_without_window() -> None:
    assert build_jsm_jql("SUP") == 'project = "SUP" ORDER BY updated ASC'
    assert build_jsm_jql("SUP", 1714550400.0, 1714636800.5) == (
        'project = "SUP" AND updated >= 1714550400000 '
        "AND updated <= 1714636800500 ORDER BY updated ASC"
    )


# ------------------------------------------------------------- credentials


def test_missing_token_raises() -> None:
    connector = JiraServiceManagementConnector(jsm_base_url=BASE_URL, project_key="SUP")
    with pytest.raises(ConnectorMissingCredentialError):
        connector.load_credentials({"jira_user_email": "agent@acme.com"})
    with pytest.raises(ConnectorMissingCredentialError):
        _ = connector.session


def test_cloud_uses_basic_auth_and_dc_uses_bearer_token() -> None:
    cloud = _connector(cloud=True)
    assert cloud.session.auth == ("agent@acme.com", "token")
    assert "Authorization" not in cloud.session.headers

    data_center = _connector(cloud=False)
    assert data_center.session.auth is None
    assert data_center.session.headers["Authorization"] == "Bearer token"


# ----------------------------------------------------------------- indexing


def test_cloud_poll_paginates_with_next_page_token_and_builds_documents(
    fake: FakeJsm,
) -> None:
    pages = {
        None: {"issues": [_issue("SUP-1")], "nextPageToken": "p2", "isLast": False},
        "p2": {"issues": [_issue("SUP-2")], "isLast": True},
    }
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda params: (200, pages[params.get("nextPageToken")]),
    )
    _route_issue_details(fake, ["SUP-1", "SUP-2"])

    connector = _connector()
    docs = _all_docs(connector.poll_source(1714550400, 1714636800))

    assert [doc.semantic_identifier for doc in docs] == [
        "SUP-1: Printer on fire (SUP-1)",
        "SUP-2: Printer on fire (SUP-2)",
    ]
    search_calls = [c for c in fake.calls if c[1] == "/rest/api/3/search/jql"]
    assert len(search_calls) == 2
    first_params = search_calls[0][2]
    assert first_params["jql"] == build_jsm_jql("SUP", 1714550400, 1714636800)
    assert first_params["expand"] == "renderedFields"
    assert "nextPageToken" not in first_params
    assert search_calls[1][2]["nextPageToken"] == "p2"

    doc = docs[0]
    link = f"{BASE_URL}/browse/SUP-1"
    assert doc.id == "JIRA_SERVICE_MANAGEMENT_" + link
    assert doc.source == DocumentSource.JIRA_SERVICE_DESK
    assert doc.sections[0].link == link
    text = doc.sections[0].text or ""
    assert text.startswith("SUP-1: Printer on fire (SUP-1)")
    assert "floor 2" in text and "<b>" not in text
    assert "[public reply] Alan Agent" in text
    assert "[internal note] Alan Agent" in text
    assert "Customer is a VIP, escalate." in text

    assert doc.metadata == {
        "key": "SUP-1",
        "status": "Waiting for support",
        "priority": "High",
        "issuetype": "[System] Incident",
        "reporter": "Carla Customer",
        "assignee": "Alan Agent",
        "created": "2024-05-01T08:30:00.000+0000",
        "updated": "2024-05-02T09:00:00.000+0000",
        "labels": ["hardware", "office-2"],
        "request_type": "Report a hardware problem",
        "customer_portal_url": f"{BASE_URL}/servicedesk/customer/portal/1/SUP-1",
        "customer_status": "Waiting for support",
    }
    assert doc.doc_updated_at == datetime(2024, 5, 2, 9, 0, tzinfo=timezone.utc)
    assert doc.doc_created_at == datetime(2024, 5, 1, 8, 30, tzinfo=timezone.utc)
    assert [o.email for o in doc.primary_owners or []] == ["alan@acme.com"]
    assert [o.email for o in doc.secondary_owners or []] == ["carla@customer.io"]


def test_cloud_continues_when_a_page_has_a_token_but_no_is_last(
    fake: FakeJsm,
) -> None:
    pages = {
        None: {"issues": [_issue("SUP-1")], "nextPageToken": "p2"},
        "p2": {"issues": [_issue("SUP-2")]},
    }
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda params: (200, pages[params.get("nextPageToken")]),
    )
    _route_issue_details(fake, ["SUP-1", "SUP-2"])

    docs = _all_docs(_connector().load_from_state())

    assert [doc.metadata["key"] for doc in docs] == ["SUP-1", "SUP-2"]
    search_calls = [c for c in fake.calls if c[1] == "/rest/api/3/search/jql"]
    assert len(search_calls) == 2
    assert search_calls[1][2]["nextPageToken"] == "p2"


def test_data_center_paginates_by_issue_key(
    fake: FakeJsm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jsm_module, "_SEARCH_PAGE_SIZE", 2)
    issues = [_issue(f"SUP-{i}") for i in range(1, 4)]

    def search(params: dict[str, Any]) -> tuple[int, Any]:
        jql = params["jql"]
        remaining = issues
        if "key >" in jql:
            after = jql.split('key > "')[1].split('"')[0]
            remaining = [issue for issue in issues if issue["key"] > after]
        return 200, {"issues": remaining[:2], "total": len(issues)}

    fake.route("GET", "/rest/api/2/search", search)
    _route_issue_details(fake, [issue["key"] for issue in issues])

    docs = _all_docs(_connector(cloud=False).load_from_state())

    assert [doc.metadata["key"] for doc in docs] == ["SUP-1", "SUP-2", "SUP-3"]
    jqls = [c[2]["jql"] for c in fake.calls if c[1] == "/rest/api/2/search"]
    assert jqls[0] == 'project = "SUP" ORDER BY key ASC'
    assert 'key > "SUP-2"' in jqls[1]
    assert "startAt" not in fake.calls[0][2]
    assert "/rest/api/3/search/jql" not in fake.paths()


def test_data_center_does_not_skip_tickets_when_results_are_reordered(
    fake: FakeJsm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concurrent update that would move an early ticket to the end must not
    hide a later ticket from the next page (pruning would delete it)."""
    monkeypatch.setattr(jsm_module, "_SEARCH_PAGE_SIZE", 2)
    page_one = [_issue("SUP-1"), _issue("SUP-2")]
    # After page one, SUP-1 is updated and would sort last under ORDER BY updated,
    # so startAt=2 would have returned [SUP-1] and skipped SUP-3.
    page_two = [_issue("SUP-3")]

    def search(params: dict[str, Any]) -> tuple[int, Any]:
        if 'key > "SUP-3"' in params["jql"]:
            return 200, {"issues": []}
        if 'key > "SUP-2"' in params["jql"]:
            return 200, {"issues": page_two}
        return 200, {"issues": page_one}

    fake.route("GET", "/rest/api/2/search", search)
    _route_issue_details(fake, ["SUP-1", "SUP-2", "SUP-3"])

    docs = _all_docs(_connector(cloud=False).load_from_state())
    assert [doc.metadata["key"] for doc in docs] == ["SUP-1", "SUP-2", "SUP-3"]


def test_data_center_short_pages_do_not_end_enumeration(
    fake: FakeJsm, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Data Center caps results per request (`jira.search.views.default.max`),
    which can be below our page size. A short page is not the last page: keep
    going from the last key until a page is empty, so pruning never sees a
    partial ticket list."""
    monkeypatch.setattr(jsm_module, "_SEARCH_PAGE_SIZE", 3)
    issues = [_issue(f"SUP-{i}") for i in range(1, 5)]

    def search(params: dict[str, Any]) -> tuple[int, Any]:
        jql = params["jql"]
        remaining = issues
        if "key >" in jql:
            after = jql.split('key > "')[1].split('"')[0]
            remaining = [issue for issue in issues if issue["key"] > after]
        # server-side cap of 1 issue per request, below maxResults=3
        return 200, {"issues": remaining[:1], "maxResults": 1}

    fake.route("GET", "/rest/api/2/search", search)
    _route_issue_details(fake, [issue["key"] for issue in issues])

    docs = _all_docs(_connector(cloud=False).load_from_state())

    assert [doc.metadata["key"] for doc in docs] == [
        "SUP-1",
        "SUP-2",
        "SUP-3",
        "SUP-4",
    ]
    searches = [c for c in fake.calls if c[1] == "/rest/api/2/search"]
    # four one-issue pages, then the empty page that ends enumeration
    assert len(searches) == 5
    assert 'key > "SUP-4"' in searches[-1][2]["jql"]


def test_internal_comments_can_be_excluded(fake: FakeJsm) -> None:
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda _params: (200, {"issues": [_issue("SUP-1")], "isLast": True}),
    )
    _route_issue_details(fake, ["SUP-1"])

    connector = _connector(include_internal_comments=False)
    doc = _all_docs(connector.load_from_state())[0]
    text = doc.sections[0].text or ""

    comment_params = next(
        c[2] for c in fake.calls if c[1] == "/rest/servicedeskapi/request/SUP-1/comment"
    )
    assert comment_params["internal"] == "false"
    assert "Have you tried turning it off?" in text
    assert "VIP" not in text
    assert "[internal note]" not in text


def test_comment_email_blacklist_drops_authors(fake: FakeJsm) -> None:
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda _params: (200, {"issues": [_issue("SUP-1")], "isLast": True}),
    )
    _route_issue_details(fake, ["SUP-1"])

    connector = _connector(comment_email_blacklist=[" BOT@acme.com "])
    text = _all_docs(connector.load_from_state())[0].sections[0].text or ""

    assert "Automatic reply" not in text
    assert "Have you tried turning it off?" in text


def test_comments_are_paginated(fake: FakeJsm) -> None:
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda _params: (200, {"issues": [_issue("SUP-1")], "isLast": True}),
    )
    fake.route(
        "GET",
        "/rest/servicedeskapi/request/SUP-1",
        lambda _params: (200, _request("SUP-1")),
    )

    def comments(params: dict[str, Any]) -> tuple[int, Any]:
        page = COMMENTS[params["start"] : params["start"] + 1]
        last = params["start"] + 1 >= len(COMMENTS)
        return 200, {"values": page, "isLastPage": last}

    fake.route("GET", "/rest/servicedeskapi/request/SUP-1/comment", comments)

    text = _all_docs(_connector().load_from_state())[0].sections[0].text or ""

    starts = [
        c[2]["start"]
        for c in fake.calls
        if c[1] == "/rest/servicedeskapi/request/SUP-1/comment"
    ]
    assert starts == [0, 1, 2]
    for comment in COMMENTS:
        assert comment["body"] in text


def test_issue_that_is_not_a_customer_request_is_still_indexed(
    fake: FakeJsm,
) -> None:
    # e.g. a task created in Jira directly: the servicedeskapi answers 404
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda _params: (200, {"issues": [_issue("SUP-9")], "isLast": True}),
    )

    doc = _all_docs(_connector().load_from_state())[0]

    assert doc.metadata["key"] == "SUP-9"
    assert "request_type" not in doc.metadata
    assert "Comments:" not in (doc.sections[0].text or "")
    # no comment lookup for an issue that is not a request
    assert "/rest/servicedeskapi/request/SUP-9/comment" not in fake.paths()


def test_unrendered_adf_description_is_skipped(fake: FakeJsm) -> None:
    issue = _issue("SUP-1")
    issue["renderedFields"] = {}
    issue["fields"]["description"] = {"type": "doc", "content": []}
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda _params: (200, {"issues": [issue], "isLast": True}),
    )
    _route_issue_details(fake, ["SUP-1"])

    text = _all_docs(_connector().load_from_state())[0].sections[0].text or ""

    assert "'type'" not in text
    assert text.startswith("SUP-1: Printer on fire (SUP-1)")


def test_documents_are_batched(fake: FakeJsm) -> None:
    issues = [_issue(f"SUP-{i}") for i in range(1, 6)]
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda _params: (200, {"issues": issues, "isLast": True}),
    )
    _route_issue_details(fake, [issue["key"] for issue in issues])

    batches = list(_connector(batch_size=2).load_from_state())

    assert [len(batch) for batch in batches] == [2, 2, 1]


def test_auth_error_while_indexing_raises_credential_expired(fake: FakeJsm) -> None:
    fake.route("GET", "/rest/api/3/search/jql", lambda _params: (401, {}))

    with pytest.raises(CredentialExpiredError):
        list(_connector().load_from_state())


def test_retryable_http_statuses_are_retried_inside_the_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.sleep", lambda *_args, **_kwargs: None)
    attempts = {"n": 0}

    def request(_method: str, _url: str, **_kwargs: Any) -> MagicMock:
        attempts["n"] += 1
        if attempts["n"] < 3:
            return _response(503, {"error": "unavailable"})
        return _response(200, {"ok": True})

    connector = _connector()
    monkeypatch.setattr(connector.session, "request", request)

    assert connector._request("GET", "/rest/api/3/search/jql") == {"ok": True}
    assert attempts["n"] == 3


def test_permanent_auth_errors_are_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.sleep", lambda *_args, **_kwargs: None)
    attempts = {"n": 0}

    def request(_method: str, _url: str, **_kwargs: Any) -> MagicMock:
        attempts["n"] += 1
        return _response(401, {"error": "unauthorized"})

    connector = _connector()
    monkeypatch.setattr(connector.session, "request", request)

    with pytest.raises(jsm_module.JiraServiceManagementApiError) as exc_info:
        connector._request("GET", "/rest/api/3/search/jql")
    assert exc_info.value.status_code == 401
    assert attempts["n"] == 1


def test_optional_404_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda *_args, **_kwargs: None)
    attempts = {"n": 0}

    def request(_method: str, _url: str, **_kwargs: Any) -> MagicMock:
        attempts["n"] += 1
        return _response(404, {"errorMessages": ["not found"]})

    connector = _connector()
    monkeypatch.setattr(connector.session, "request", request)

    assert (
        connector._request(
            "GET", "/rest/servicedeskapi/request/SUP-1", allow_not_found=True
        )
        is None
    )
    assert attempts["n"] == 1


# ---------------------------------------------------------------- slim docs


def test_slim_docs_cover_every_ticket_without_a_time_window(fake: FakeJsm) -> None:
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda _params: (
            200,
            {"issues": [_issue("SUP-1"), _issue("SUP-2")], "isLast": True},
        ),
    )

    batches = list(_connector().retrieve_all_slim_docs(start=1, end=2))

    slim_docs = [
        doc for batch in batches for doc in batch if isinstance(doc, SlimDocument)
    ]
    assert len(slim_docs) == sum(len(batch) for batch in batches)
    assert [doc.id for doc in slim_docs] == [
        f"JIRA_SERVICE_MANAGEMENT_{BASE_URL}/browse/SUP-1",
        f"JIRA_SERVICE_MANAGEMENT_{BASE_URL}/browse/SUP-2",
    ]
    params = fake.calls[0][2]
    assert params["jql"] == build_jsm_jql("SUP")
    assert params["fields"] == "created"
    assert "expand" not in params
    # slim docs never fetch request details or comments
    assert all(not path.startswith("/rest/servicedeskapi") for path in fake.paths())


# --------------------------------------------------------------- validation


def _route_service_desks(fake: FakeJsm, project_keys: list[str]) -> None:
    desks = [
        {"id": str(i), "projectKey": key, "projectName": key}
        for i, key in enumerate(project_keys, start=1)
    ]

    def handler(params: dict[str, Any]) -> tuple[int, Any]:
        start = params["start"]
        page = desks[start : start + 1]
        return 200, {"values": page, "isLastPage": start + 1 >= len(desks)}

    fake.route("GET", "/rest/servicedeskapi/servicedesk", handler)


def test_validate_finds_project_across_service_desk_pages(fake: FakeJsm) -> None:
    _route_service_desks(fake, ["IT", "HR", "sup"])
    fake.route(
        "GET",
        "/rest/api/3/search/jql",
        lambda _params: (200, {"issues": [], "isLast": True}),
    )

    connector = _connector()
    connector.validate_connector_settings()

    assert connector._service_desk_id == "3"
    search = next(c[2] for c in fake.calls if c[1] == "/rest/api/3/search/jql")
    assert search["maxResults"] == 1


def test_validate_rejects_unknown_project(fake: FakeJsm) -> None:
    _route_service_desks(fake, ["IT"])

    with pytest.raises(ConnectorValidationError, match="SUP"):
        _connector().validate_connector_settings()


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, CredentialExpiredError),
        (403, InsufficientPermissionsError),
        (404, ConnectorValidationError),
        (500, UnexpectedValidationError),
    ],
)
def test_validate_maps_http_errors(
    fake: FakeJsm, status: int, error: type[Exception]
) -> None:
    fake.route("GET", "/rest/servicedeskapi/servicedesk", lambda _params: (status, {}))

    with pytest.raises(error):
        _connector().validate_connector_settings()


def test_validate_maps_search_permission_error(fake: FakeJsm) -> None:
    _route_service_desks(fake, ["SUP"])
    fake.route("GET", "/rest/api/3/search/jql", lambda _params: (403, {}))

    with pytest.raises(InsufficientPermissionsError):
        _connector().validate_connector_settings()


# ------------------------------------------------------------------- config


def test_config_accepts_a_project_key() -> None:
    config = JiraServiceManagementConnectorConfig.model_validate(
        {"jsm_base_url": BASE_URL, "project_key": " SUP "}
    )
    assert config.project_key == "SUP"
    assert config.include_internal_comments is True


@pytest.mark.parametrize("project_key", ["", "  ", 'SUP" OR project = "X', "A B"])
def test_config_rejects_values_that_are_not_a_project_key(project_key: str) -> None:
    with pytest.raises(ValueError):
        JiraServiceManagementConnectorConfig.model_validate(
            {"jsm_base_url": BASE_URL, "project_key": project_key}
        )
