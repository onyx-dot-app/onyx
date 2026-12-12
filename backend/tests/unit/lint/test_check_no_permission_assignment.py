"""The permission-assignment check flags a hand-set effective_permissions or
is_group_manager, honours the allow marker only with a reason, and ratchets
each file against the baseline."""

from pathlib import Path

import pytest
from lint import check_no_permission_assignment

_FILE = "backend/tests/external_dependency_unit/db/test_fixture.py"


@pytest.mark.parametrize(
    "source",
    [
        "user = make()\nuser.effective_permissions = ['admin']",
        "user = make()\nuser.is_group_manager = True",
        "user = make()\nuser.effective_permissions += ['admin']",
        "from onyx.db.models import User\nUser(email='a', is_group_manager=True)",
        "from onyx.db import models\nmodels.User(effective_permissions=['basic'])",
        "user = make()\nsetattr(user, 'is_group_manager', True)",
    ],
)
def test_assignment_is_flagged(source: str) -> None:
    assert check_no_permission_assignment.find_violations(source) == [2]


@pytest.mark.parametrize(
    "source",
    [
        "user = make()\nassert user.effective_permissions == []",
        "user = make()\nsession.refresh(user, ['effective_permissions'])",
        "from unittest.mock import MagicMock\nMagicMock(effective_permissions=['admin'])",
        "UserInfo(effective_permissions=perms, is_group_manager=False)",
        "user = make()\n# permission-assignment: allow a unit test user is never saved\n"
        "user.is_group_manager = True",
    ],
)
def test_other_use_is_not_flagged(source: str) -> None:
    assert check_no_permission_assignment.find_violations(source) == []


def test_marker_needs_a_reason() -> None:
    source = (
        "user = make()\nuser.is_group_manager = True  # permission-assignment: allow\n"
    )
    assert check_no_permission_assignment.find_violations(source) == [2]


def test_a_destructured_assignment_is_flagged() -> None:
    source = (
        "user = make()\nuser.effective_permissions, user.is_group_manager = [], True\n"
    )
    assert check_no_permission_assignment.find_violations(source) == [2, 2]


def test_an_inline_marker_covers_only_its_own_line() -> None:
    source = (
        "user = make()\n"
        "user.is_group_manager = True  # permission-assignment: allow unit mock\n"
        "user.effective_permissions = []\n"
    )
    assert check_no_permission_assignment.find_violations(source) == [3]


def test_a_new_use_fails_against_the_baseline(tmp_path: Path) -> None:
    target = tmp_path / _FILE
    target.parent.mkdir(parents=True)
    for root in check_no_permission_assignment.SCAN_ROOTS:
        (tmp_path / root).mkdir(parents=True, exist_ok=True)
    baseline = tmp_path / "baseline.txt"
    target.write_text("user = make()\nuser.is_group_manager = True\n")
    baseline.write_text(f"{_FILE} 1\n")
    assert (
        check_no_permission_assignment.main(
            ["--baseline", str(baseline)], repo_root=tmp_path
        )
        == 0
    )

    target.write_text(
        "user = make()\nuser.is_group_manager = True\nuser.effective_permissions = []\n"
    )
    assert (
        check_no_permission_assignment.main(
            ["--baseline", str(baseline)], repo_root=tmp_path
        )
        == 1
    )

    target.write_text("user = make()\n")
    assert (
        check_no_permission_assignment.main(
            ["--baseline", str(baseline)], repo_root=tmp_path
        )
        == 1
    )
