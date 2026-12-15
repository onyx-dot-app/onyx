import contextlib
from collections.abc import Callable, Generator
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _no_document_write_lock() -> Generator[None, None, None]:
    """The user-file delete and project sync take the document write lock in
    the cache, which unit tests do not run."""

    @contextlib.contextmanager
    def lock(*_args: object, **_kwargs: object) -> Generator[Callable[[], None]]:
        yield lambda: None

    with patch(
        "onyx.background.celery.tasks.user_file_processing.tasks.document_write_lock",
        lock,
    ):
        yield
