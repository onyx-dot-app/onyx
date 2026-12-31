from collections.abc import Callable
from typing import Any

import pytest

from onyx.connectors.jira.connector import JiraConnector, process_jira_issue
from onyx.connectors.jira.utils import issue_field_text


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, ""),
        ("plain text", "plain text"),
        (42, "42"),
        (True, "True"),
        ({"value": "High"}, "High"),
        ({"name": "In Progress"}, "In Progress"),
        ({"displayName": "Jane Doe"}, "Jane Doe"),
        (
            {"value": "Hardware", "child": {"value": "Laptop"}},
            "Hardware, Laptop",
        ),
        ([{"value": "alpha"}, {"value": "beta"}], "alpha, beta"),
        (["one", "two"], "one, two"),
        ({"unexpected": "shape"}, ""),
        (
            {
                "type": "doc",
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": "rich custom text"}],
                    }
                ],
            },
            "rich custom text",
        ),
    ],
)
def test_issue_field_text(value: Any, expected: str) -> None:
    assert issue_field_text(value) == expected


def test_additional_fields_appended_to_indexed_text(
    create_mock_issue: Callable[..., dict[str, Any]],
) -> None:
    issue = create_mock_issue(
        key="TEST-1",
        summary="Customized issue",
        description="Standard description",
        comments=[{"body": "A comment"}],
    )
    issue["fields"]["customfield_67890"] = "Root cause lives here"
    issue["fields"]["customfield_12345"] = [{"value": "alpha"}, {"value": "beta"}]

    doc = process_jira_issue(
        "https://jira.example.com",
        issue,
        additional_fields_to_index=("customfield_67890", "customfield_12345"),
    )

    assert doc is not None
    text = doc.sections[0].text or ""
    assert "Standard description" in text
    assert "Root cause lives here" in text
    assert "alpha, beta" in text
    assert "Comment: A comment" in text


def test_additional_fields_accept_comma_separated_keys() -> None:
    connector = JiraConnector(
        jira_base_url="https://jira.example.com",
        additional_fields_to_index=[
            "customfield_10001, customfield_10002",
            " customfield_10003 ",
            "",
        ],
    )

    assert connector.additional_fields_to_index == (
        "customfield_10001",
        "customfield_10002",
        "customfield_10003",
    )


def test_issue_without_description_still_indexes(
    create_mock_issue: Callable[..., dict[str, Any]],
) -> None:
    """A customized project may have no description field at all (#19545)."""
    issue = create_mock_issue(
        key="TEST-2",
        summary="No description field",
        comments=[{"body": "Only a comment"}],
    )
    del issue["fields"]["description"]
    issue["fields"]["customfield_67890"] = "The real content"

    doc = process_jira_issue(
        "https://jira.example.com",
        issue,
        additional_fields_to_index=("customfield_67890",),
    )

    assert doc is not None
    text = doc.sections[0].text or ""
    assert "The real content" in text
    assert "Comment: Only a comment" in text


def test_additional_fields_default_off(
    create_mock_issue: Callable[..., dict[str, Any]],
) -> None:
    issue = create_mock_issue(key="TEST-3", description="Standard description")
    issue["fields"]["customfield_67890"] = "Not indexed by default"

    doc = process_jira_issue("https://jira.example.com", issue)

    assert doc is not None
    assert "Not indexed by default" not in (doc.sections[0].text or "")


def test_missing_additional_field_is_skipped(
    create_mock_issue: Callable[..., dict[str, Any]],
) -> None:
    issue = create_mock_issue(key="TEST-4", description="Standard description")

    doc = process_jira_issue(
        "https://jira.example.com",
        issue,
        additional_fields_to_index=("customfield_does_not_exist",),
    )

    assert doc is not None
    assert "Standard description" in (doc.sections[0].text or "")
