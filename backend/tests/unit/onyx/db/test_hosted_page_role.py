"""The roles of a hosted page compare by what they allow, not by name."""

from itertools import permutations

import pytest

from onyx.db.enums import HostedPageRole
from onyx.server.query_and_chat.models import HostedPageShareRequest

_LOWEST_FIRST = [
    HostedPageRole.VIEWER,
    HostedPageRole.COMMENTER,
    HostedPageRole.EDITOR,
    HostedPageRole.OWNER,
]


def test_the_roles_are_ordered_lowest_first() -> None:
    assert list(HostedPageRole) == _LOWEST_FIRST
    for roles in permutations(HostedPageRole):
        assert sorted(roles) == _LOWEST_FIRST
        assert max(roles) is HostedPageRole.OWNER
        assert min(roles) is HostedPageRole.VIEWER
    for lower, higher in zip(_LOWEST_FIRST, _LOWEST_FIRST[1:], strict=False):
        assert lower < higher and lower <= higher
        assert higher > lower and higher >= lower
        assert not higher < lower and not lower >= higher
    assert HostedPageRole.EDITOR >= HostedPageRole.EDITOR
    assert HostedPageRole.EDITOR <= HostedPageRole.EDITOR


def test_a_role_compares_with_its_stored_name() -> None:
    assert HostedPageRole.EDITOR > "COMMENTER"
    assert HostedPageRole.VIEWER < "COMMENTER"
    with pytest.raises(ValueError):
        HostedPageRole.VIEWER < "ADMIN"  # noqa: B015


@pytest.mark.parametrize("role", ["VIEWER", "COMMENTER", "EDITOR"])
def test_a_share_takes_each_role_below_the_owner(role: str) -> None:
    assert HostedPageShareRequest.model_validate({"role": role}).role is (
        HostedPageRole(role)
    )


def test_a_share_takes_no_owner_role() -> None:
    with pytest.raises(ValueError):
        HostedPageShareRequest.model_validate({"role": "OWNER"})
