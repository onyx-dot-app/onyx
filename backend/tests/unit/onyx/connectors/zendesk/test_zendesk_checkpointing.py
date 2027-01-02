import time
from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from requests.exceptions import HTTPError

from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    CredentialExpiredError,
    InsufficientPermissionsError,
)
from onyx.connectors.models import Document
from onyx.connectors.zendesk.connector import ZendeskConnector
from tests.unit.onyx.connectors.utils import load_everything_from_checkpoint_connector
from tests.unit.onyx.connectors.zendesk.utils import CREDENTIALS, set_request_function


@pytest.fixture
def mock_zendesk_client() -> MagicMock:
    """Stands in for the gateway's request function: make_request(endpoint, params)."""
    mock = MagicMock()
    mock.make_request = MagicMock()
    return mock


@pytest.fixture
def zendesk_connector(
    monkeypatch: pytest.MonkeyPatch,
    mock_zendesk_client: MagicMock,
) -> Generator[ZendeskConnector, None, None]:
    """Create a Zendesk connector with mocked client"""
    connector = ZendeskConnector(content_type="articles")
    set_request_function(monkeypatch, connector, mock_zendesk_client.make_request)
    yield connector


@pytest.fixture
def unmocked_zendesk_connector() -> Generator[ZendeskConnector, None, None]:
    """Create a Zendesk connector with unmocked client"""
    zendesk_connector = ZendeskConnector(content_type="articles")
    zendesk_connector.load_credentials(CREDENTIALS)
    yield zendesk_connector


@pytest.fixture
def create_mock_article() -> Callable[..., dict[str, Any]]:
    def _create_mock_article(
        id: int = 1,
        title: str = "Test Article",
        body: str = "Test Content",
        updated_at: str = "2023-01-01T12:00:00Z",
        author_id: str = "123",
        label_names: list[str] | None = None,
        draft: bool = False,
    ) -> dict[str, Any]:
        """Helper to create a mock article"""
        return {
            "id": id,
            "title": title,
            "body": body,
            "updated_at": updated_at,
            "author_id": author_id,
            "label_names": label_names or [],
            "draft": draft,
            "html_url": f"https://test.zendesk.com/hc/en-us/articles/{id}",
        }

    return _create_mock_article


@pytest.fixture
def create_mock_ticket() -> Callable[..., dict[str, Any]]:
    def _create_mock_ticket(
        id: int = 1,
        subject: str = "Test Ticket",
        description: str = "Test Description",
        updated_at: str = "2023-01-01T12:00:00Z",
        submitter_id: str = "123",
        status: str = "open",
        priority: str = "normal",
        tags: list[str] | None = None,
        ticket_type: str = "question",
    ) -> dict[str, Any]:
        """Helper to create a mock ticket"""
        return {
            "id": id,
            "subject": subject,
            "description": description,
            "updated_at": updated_at,
            "submitter_id": submitter_id,
            "status": status,
            "priority": priority,
            "tags": tags or [],
            "type": ticket_type,
            "url": f"https://test.zendesk.com/agent/tickets/{id}",
        }

    return _create_mock_ticket


@pytest.fixture
def create_mock_author() -> Callable[..., dict[str, Any]]:
    def _create_mock_author(
        id: str = "123",
        name: str = "Test User",
        email: str = "test@example.com",
    ) -> dict[str, Any]:
        """Helper to create a mock author"""
        return {
            "user": {
                "id": id,
                "name": name,
                "email": email,
            }
        }

    return _create_mock_author


def test_load_from_checkpoint_articles_happy_path(
    zendesk_connector: ZendeskConnector,
    mock_zendesk_client: MagicMock,
    create_mock_article: Callable[..., dict[str, Any]],
    create_mock_author: Callable[..., dict[str, Any]],
) -> None:
    """Test loading articles from checkpoint - happy path"""
    mock_article1 = create_mock_article(id=1, title="Article 1")
    mock_article2 = create_mock_article(id=2, title="Article 2")
    mock_author = create_mock_author()

    mock_zendesk_client.make_request.side_effect = [
        # First call: content tags
        {"records": []},
        {
            "articles": [mock_article1, mock_article2],
            "meta": {
                "has_more": False,
                "after_cursor": None,
            },
        },
        mock_author,
    ]

    end_time = time.time()
    outputs = load_everything_from_checkpoint_connector(zendesk_connector, 0, end_time)

    assert len(outputs) == 2
    assert outputs[0].next_checkpoint.cached_content_tags is not None

    assert len(outputs[1].items) == 2

    # Check first document
    doc1 = outputs[1].items[0]
    assert isinstance(doc1, Document)
    assert doc1.id == "article:1"
    assert doc1.semantic_identifier == "Article 1"
    assert doc1.source == DocumentSource.ZENDESK

    doc2 = outputs[1].items[1]
    assert isinstance(doc2, Document)
    assert doc2.id == "article:2"
    assert doc2.semantic_identifier == "Article 2"
    assert doc2.source == DocumentSource.ZENDESK

    assert not outputs[1].next_checkpoint.has_more


def test_load_from_checkpoint_tickets_happy_path(
    zendesk_connector: ZendeskConnector,
    mock_zendesk_client: MagicMock,
    create_mock_ticket: Callable[..., dict[str, Any]],
    create_mock_author: Callable[..., dict[str, Any]],
) -> None:
    """Test loading tickets from checkpoint - happy path"""
    zendesk_connector.content_type = "tickets"

    mock_ticket1 = create_mock_ticket(id=1, subject="Ticket 1")
    mock_ticket2 = create_mock_ticket(id=2, subject="Ticket 2")
    mock_author = create_mock_author()

    mock_zendesk_client.make_request.side_effect = [
        # First call: tickets page (tickets read no content tags)
        {
            "tickets": [mock_ticket1, mock_ticket2],
            "end_of_stream": True,
            "end_time": int(time.time()),
        },
        mock_author,
        {"comments": []},
        {"comments": []},
    ]

    end_time = time.time()
    outputs = load_everything_from_checkpoint_connector(zendesk_connector, 0, end_time)

    assert len(outputs) == 2
    assert outputs[0].next_checkpoint.cached_content_tags is not None
    assert len(outputs[1].items) == 2

    # Check first document
    doc1 = outputs[1].items[0]
    print(doc1, type(doc1))
    assert isinstance(doc1, Document)
    assert doc1.id == "zendesk_ticket_1"
    assert doc1.semantic_identifier == "Ticket #1: Ticket 1"
    assert doc1.source == DocumentSource.ZENDESK

    doc2 = outputs[1].items[1]
    assert isinstance(doc2, Document)
    assert doc2.id == "zendesk_ticket_2"
    assert doc2.semantic_identifier == "Ticket #2: Ticket 2"
    assert doc2.source == DocumentSource.ZENDESK

    assert not outputs[1].next_checkpoint.has_more


def test_load_from_checkpoint_with_rate_limit(
    unmocked_zendesk_connector: ZendeskConnector,
    create_mock_article: Callable[..., dict[str, Any]],
    create_mock_author: Callable[..., dict[str, Any]],
) -> None:
    """Test loading from checkpoint with rate limit handling"""
    zendesk_connector = unmocked_zendesk_connector
    mock_article = create_mock_article()
    mock_author = create_mock_author()
    author_response = MagicMock()
    author_response.status_code = 200
    author_response.json.return_value = mock_author

    rate_limit_response = MagicMock()
    rate_limit_response.status_code = 429
    rate_limit_response.headers = {"Retry-After": "60"}
    rate_limit_response.raise_for_status.side_effect = HTTPError(
        response=rate_limit_response
    )

    success_response = MagicMock()
    success_response.status_code = 200
    success_response.json.return_value = {
        "articles": [mock_article],
        "meta": {
            "has_more": False,
            "after_cursor": None,
        },
    }

    # Mock Session.get to simulate rate limit then success
    with patch(
        "onyx.connectors.zendesk.source_operations.requests.Session.get"
    ) as mock_get:
        mock_get.side_effect = [
            # First call: content tags
            MagicMock(
                status_code=200,
                json=lambda: {"records": [], "meta": {"has_more": False}},
            ),
            # Second call: articles page (rate limited)
            rate_limit_response,
            # Third call: articles page (after rate limit)
            success_response,
            author_response,
        ]

        end_time = time.time()
        with patch(
            "onyx.connectors.zendesk.source_operations.time.sleep"
        ) as mock_sleep:
            outputs = load_everything_from_checkpoint_connector(
                zendesk_connector, 0, end_time
            )
            assert mock_sleep.call_count == 2
            sleep_durations = [c.args[0] for c in mock_sleep.call_args_list]
            # Explicit Retry-After sleep from the 429 handler
            assert sleep_durations[0] == 60
            assert 0.1 <= sleep_durations[1] < 1.1

        # Check that we got the document after rate limit was handled
        assert len(outputs) == 2
        assert outputs[0].next_checkpoint.cached_content_tags is not None
        assert len(outputs[1].items) == 1
        assert isinstance(outputs[1].items[0], Document)
        assert outputs[1].items[0].id == "article:1"

        assert mock_get.call_count == 4
        # First call should be for content tags
        args, kwargs = mock_get.call_args_list[0]
        assert "guide/content_tags" in args[0]
        # Second call should be for articles (rate limited)
        args, kwargs = mock_get.call_args_list[1]
        assert "help_center/articles" in args[0]
        args, kwargs = mock_get.call_args_list[2]
        assert "help_center/articles" in args[0]
        args, kwargs = mock_get.call_args_list[3]
        assert "users/123" in args[0]


def test_load_from_checkpoint_with_empty_response(
    zendesk_connector: ZendeskConnector,
    mock_zendesk_client: MagicMock,
) -> None:
    """Test loading from checkpoint with empty response"""
    mock_zendesk_client.make_request.side_effect = [
        # First call: content tags
        {"records": []},
        # Second call: empty articles page
        {
            "articles": [],
            "meta": {
                "has_more": False,
                "after_cursor": None,
            },
        },
    ]

    end_time = time.time()
    outputs = load_everything_from_checkpoint_connector(zendesk_connector, 0, end_time)

    assert len(outputs) == 2
    assert outputs[0].next_checkpoint.cached_content_tags is not None
    assert len(outputs[1].items) == 0
    assert not outputs[1].next_checkpoint.has_more


def test_load_from_checkpoint_with_skipped_article(
    zendesk_connector: ZendeskConnector,
    mock_zendesk_client: MagicMock,
    create_mock_article: Callable[..., dict[str, Any]],
) -> None:
    """Test loading from checkpoint with an article that should be skipped"""
    mock_article = create_mock_article(draft=True)
    mock_zendesk_client.make_request.side_effect = [
        # First call: content tags
        {"records": []},
        {
            "articles": [mock_article],
            "meta": {
                "has_more": False,
                "after_cursor": None,
            },
        },
    ]

    end_time = time.time()
    outputs = load_everything_from_checkpoint_connector(zendesk_connector, 0, end_time)

    assert len(outputs) == 2
    assert outputs[0].next_checkpoint.cached_content_tags is not None
    assert len(outputs[1].items) == 0
    assert not outputs[1].next_checkpoint.has_more


def test_load_from_checkpoint_with_skipped_ticket(
    zendesk_connector: ZendeskConnector,
    mock_zendesk_client: MagicMock,
    create_mock_ticket: Callable[..., dict[str, Any]],
) -> None:
    """Test loading from checkpoint with a deleted ticket"""
    zendesk_connector.content_type = "tickets"

    mock_ticket = create_mock_ticket(status="deleted")
    mock_zendesk_client.make_request.side_effect = [
        # First call: tickets page with deleted ticket
        {
            "tickets": [mock_ticket],
            "end_of_stream": True,
            "end_time": int(time.time()),
        },
    ]

    end_time = time.time()
    outputs = load_everything_from_checkpoint_connector(zendesk_connector, 0, end_time)

    assert len(outputs) == 2
    assert outputs[0].next_checkpoint.cached_content_tags is not None
    assert len(outputs[1].items) == 0
    assert not outputs[1].next_checkpoint.has_more


@pytest.mark.parametrize(
    "status_code,expected_exception,expected_message",
    [
        (
            401,
            CredentialExpiredError,
            "Your Zendesk credentials appear to be invalid or expired",
        ),
        (
            403,
            InsufficientPermissionsError,
            "Your Zendesk credential does not have sufficient permissions",
        ),
        (
            404,
            ConnectorValidationError,
            "Zendesk resource not found",
        ),
    ],
)
def test_validate_connector_settings_errors(
    zendesk_connector: ZendeskConnector,
    mock_zendesk_client: MagicMock,
    status_code: int,
    expected_exception: type[Exception],
    expected_message: str,
) -> None:
    """Test validation with various error scenarios"""
    mock_response = MagicMock()
    mock_response.status_code = status_code
    error = HTTPError(response=mock_response)

    mock_zendesk_client.make_request.side_effect = error

    with pytest.raises(expected_exception) as excinfo:
        print("excinfo", excinfo)
        zendesk_connector.validate_connector_settings()

    assert expected_message in str(excinfo.value)


def test_validate_connector_settings_success(
    zendesk_connector: ZendeskConnector,
    mock_zendesk_client: MagicMock,
) -> None:
    """Test successful validation"""
    mock_zendesk_client.make_request.return_value = {
        "articles": [],
        "meta": {"has_more": False},
    }

    zendesk_connector.validate_connector_settings()


def _ticket_request_function(
    pages: list[list[dict[str, Any]]],
    comment_author_ids: list[int],
    users: dict[int, dict[str, Any] | None],
    user_reads: list[int],
) -> Callable[[str, dict[str, Any]], dict[str, Any]]:
    """A Zendesk with the same comments on each ticket. A user that is None
    fails with HTTP 503."""

    def request(endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        if endpoint == "incremental/tickets.json":
            index = int(params["start_time"])
            return {
                "tickets": pages[index],
                "end_time": index + 1,
                "end_of_stream": index == len(pages) - 1,
            }
        if endpoint.endswith("/comments"):
            return {
                "comments": [
                    {"id": n, "author_id": author_id, "body": f"Comment {n}"}
                    for n, author_id in enumerate(comment_author_ids)
                ],
                "meta": {"has_more": False},
            }
        user_id = int(endpoint.removeprefix("users/"))
        user_reads.append(user_id)
        user = users[user_id]
        if user is None:
            raise HTTPError(response=MagicMock(status_code=503))
        return {"user": {"id": user_id, **user}}

    return request


def test_each_ticket_author_is_read_once(
    monkeypatch: pytest.MonkeyPatch,
    create_mock_ticket: Callable[..., dict[str, Any]],
) -> None:
    """Also across pages, and also for the users without an email or a name.
    The checkpoint stores only the users with both."""
    connector = ZendeskConnector(content_type="tickets")
    user_reads: list[int] = []
    set_request_function(
        monkeypatch,
        connector,
        _ticket_request_function(
            pages=[
                [create_mock_ticket(id=1, submitter_id=1)],
                [create_mock_ticket(id=2, submitter_id=2)],
            ],
            comment_author_ids=[1, 2, 3, 2, 1, 3],
            users={
                1: {"name": "Has Both", "email": "both@example.com"},
                2: {"name": "No Email", "email": None},
                3: {"name": None, "email": "no-name@example.com"},
            },
            user_reads=user_reads,
        ),
    )

    outputs = load_everything_from_checkpoint_connector(connector, 0, time.time())

    assert user_reads == [1, 2, 3]
    docs = [item for output in outputs for item in output.items]
    assert len(docs) == 2
    for doc in docs:
        assert isinstance(doc, Document)
        text = doc.sections[0].text
        assert text is not None
        assert text.count("Comment by Has Both:") == 2
        assert text.count("Comment:") == 4
    author_map = outputs[1].next_checkpoint.cached_author_map
    assert author_map is not None
    assert list(author_map) == [1]


def test_a_failed_author_read_is_tried_again(
    monkeypatch: pytest.MonkeyPatch,
    create_mock_ticket: Callable[..., dict[str, Any]],
) -> None:
    connector = ZendeskConnector(content_type="tickets")
    user_reads: list[int] = []
    set_request_function(
        monkeypatch,
        connector,
        _ticket_request_function(
            pages=[[create_mock_ticket(id=1, submitter_id=1)]],
            comment_author_ids=[1],
            users={1: None},
            user_reads=user_reads,
        ),
    )

    outputs = load_everything_from_checkpoint_connector(connector, 0, time.time())

    assert user_reads == [1, 1]
    (doc,) = [item for output in outputs for item in output.items]
    assert isinstance(doc, Document)
