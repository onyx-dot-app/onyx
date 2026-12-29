from collections.abc import Iterator

import pytest

from tests.unit.onyx.connectors.notion.notion_mock_helpers import (
    MockNotion,
    running_mock_notion,
)


@pytest.fixture(scope="module")
def mock_notion_url() -> Iterator[str]:
    """One mock Notion server for the module, with Onyx pointed at it."""
    with running_mock_notion() as url:
        yield url


@pytest.fixture
def mock_notion(mock_notion_url: str) -> MockNotion:
    """The mock's control client, on an empty mock."""
    mock = MockNotion(mock_notion_url)
    mock.reset()
    return mock
