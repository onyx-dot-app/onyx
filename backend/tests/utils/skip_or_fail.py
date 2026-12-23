import os
from typing import NoReturn

import pytest


def skip_or_fail(reason: str) -> NoReturn:
    """Skip locally, but fail in CI, where a skip would hide that a test does
    not run."""
    if os.environ.get("CI"):
        pytest.fail(reason)
    pytest.skip(reason)
