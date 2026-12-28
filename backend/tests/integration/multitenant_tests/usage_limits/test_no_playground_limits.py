"""Playground off: none of the playground's limits applies to a tenant. Runs the
same cases as ``playground_tests``, which refuse each one on the playground.

CI runs this suite with the playground's plan caps set to the cases' amounts
(``USAGE_LIMIT_*_PLAYGROUND``), so each attempt goes past the plan cap too."""

from uuid import uuid4

import pytest

from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.usage_limit_cases import LIMIT_CASES, LimitCase


@pytest.mark.parametrize(
    "case",
    [case for case in LIMIT_CASES if not case.calls_llm],
    ids=lambda case: case.usage_type.value,
)
def test_no_limit_off_the_playground(case: LimitCase) -> None:
    unique = uuid4().hex
    admin = UserManager.create(
        name=f"test_{unique}", email=f"test_{unique}@example.com"
    )
    case.fill(admin)

    result = case.attempt(admin)

    assert result.allowed, result
