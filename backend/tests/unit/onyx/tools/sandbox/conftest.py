import pytest


@pytest.fixture(autouse=True)
def _library_on(library_enabled: None) -> None:
    """These tests describe the tools of a deployment with the Library. A test
    of a deployment without it turns LIBRARY_ENABLED off itself."""
