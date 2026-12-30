import time
from typing import Any
from unittest.mock import patch

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.jsm.connector import JSMConnector
from onyx.connectors.models import Document
from tests.daily.connectors.utils import load_all_from_connector
from tests.utils.secret_names import TestSecret

pytestmark = pytest.mark.secrets(
    TestSecret.JIRA_USER_EMAIL,
    TestSecret.JIRA_API_TOKEN,
    TestSecret.JIRA_API_TOKEN_SCOPED,
)

_SITE = "https://danswerai.atlassian.net"
_PROJECT = "AS"


def _make_connector(
    test_secrets: dict[TestSecret, str],
    scoped_token: bool = False,
    project_key: str | None = _PROJECT,
    **kwargs: Any,
) -> JSMConnector:
    connector = JSMConnector(
        jsm_base_url=_SITE,
        project_key=project_key,
        comment_email_blacklist=[],
        scoped_token=scoped_token,
        **kwargs,
    )
    connector.load_credentials(
        {
            "jira_user_email": test_secrets[TestSecret.JIRA_USER_EMAIL],
            "jira_api_token": (
                test_secrets[TestSecret.JIRA_API_TOKEN_SCOPED]
                if scoped_token
                else test_secrets[TestSecret.JIRA_API_TOKEN]
            ),
        }
    )
    return connector


@pytest.fixture
def jsm_connector(test_secrets: dict[TestSecret, str]) -> JSMConnector:
    return _make_connector(test_secrets)


@pytest.fixture
def jsm_connector_scoped(test_secrets: dict[TestSecret, str]) -> JSMConnector:
    return _make_connector(test_secrets, scoped_token=True)


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
def test_jsm_connector_basic(
    reset: None,  # noqa: ARG001
    jsm_connector: JSMConnector,
) -> None:
    _test_jsm_connector_basic(jsm_connector)


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
def test_jsm_connector_basic_scoped(
    reset: None,  # noqa: ARG001
    jsm_connector_scoped: JSMConnector,
) -> None:
    _test_jsm_connector_basic(jsm_connector_scoped)


def _test_jsm_connector_basic(connector: JSMConnector) -> None:
    docs = load_all_from_connector(
        connector=connector,
        start=0,
        end=time.time(),
    ).documents
    assert len(docs) == 2

    story: Document | None = None
    epic: Document | None = None
    for doc in docs:
        if doc.metadata["issuetype"] == "Story":
            story = doc
        elif doc.metadata["issuetype"] == "Epic":
            epic = doc

    assert story is not None
    assert epic is not None

    assert story.id == f"{_SITE}/browse/AS-3"
    assert story.semantic_identifier == "AS-3: Magic Answers"
    assert story.source == DocumentSource.JSM
    assert story.metadata["project"] == "AS"
    assert story.metadata["key"] == "AS-3"
    assert story.title == "AS-3 Magic Answers"

    assert len(story.sections) == 1
    section = story.sections[0]
    assert section.link == f"{_SITE}/browse/AS-3"

    assert epic.id == f"{_SITE}/browse/AS-4"
    assert epic.semantic_identifier == "AS-4: EPIC"
    assert epic.source == DocumentSource.JSM
    assert epic.metadata["project"] == "AS"
    assert epic.title == "AS-4 EPIC"


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
def test_jsm_connector_with_jql(
    reset: None,  # noqa: ARG001
    test_secrets: dict[TestSecret, str],
) -> None:
    """A JQL query overrides the project scope and narrows the sync to the
    issues it matches."""
    connector = _make_connector(
        test_secrets, jql_query="project = 'AS' AND issuetype = Story"
    )

    docs = load_all_from_connector(
        connector=connector,
        start=0,
        end=time.time(),
    ).documents

    assert len(docs) == 1
    assert docs[0].id == f"{_SITE}/browse/AS-3"
    assert docs[0].metadata["issuetype"] == "Story"


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
def test_jsm_connector_with_include_attachments(
    reset: None,  # noqa: ARG001
    test_secrets: dict[TestSecret, str],
) -> None:
    """The attachment gate indexes the same requests; attachment metadata
    joins the document when the requests have files."""
    connector = _make_connector(test_secrets, include_attachments=True)

    docs = load_all_from_connector(
        connector=connector,
        start=0,
        end=time.time(),
    ).documents

    assert len(docs) == 2
    assert all(doc.source == DocumentSource.JSM for doc in docs)


@patch(
    "onyx.file_processing.extract_file_text.get_unstructured_api_key",
    return_value=None,
)
def test_jsm_connector_without_project_resolves_service_desks(
    reset: None,  # noqa: ARG001
    test_secrets: dict[TestSecret, str],
) -> None:
    """Without a project key the sync scopes to every project behind a
    service desk."""
    connector = _make_connector(test_secrets, project_key=None)

    jql = connector._get_jql_query(0, time.time())

    project_keys = connector.source_operations.list_service_desk_project_keys()
    if project_keys:
        assert jql is not None
        assert "project" in jql
        assert "updated >=" in jql
        for key in project_keys:
            assert key in jql
    else:
        # No desk is visible: the scope is empty and JQL cannot express
        # it as a project list.
        assert jql is None
