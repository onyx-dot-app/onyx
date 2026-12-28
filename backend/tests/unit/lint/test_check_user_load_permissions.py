"""The User-load check flags a select or query of the User entity that neither
skips permissions nor carries the needed marker, leaves column selects alone,
and ratchets each file against the baseline."""

from pathlib import Path

import pytest
from lint import check_user_load_permissions

_FILE = "backend/onyx/db/listing.py"


@pytest.mark.parametrize(
    "source",
    [
        "users = session.scalars(select(User)).all()",
        "users = session.execute(select(User, Persona).join(Persona)).all()",
        "users = session.query(User).filter(User.is_active).all()",
        "users = session.scalars(sa.select(User).where(User.id == 1)).all()",
        "for user in session.query(User):\n    pass",
        "def f():\n    return select(User).where(User.id == 1)",
    ],
)
def test_user_row_load_is_flagged(source: str) -> None:
    assert len(check_user_load_permissions.find_violations(source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        "emails = session.scalars(select(User.email)).all()",
        "rows = session.execute(select(User.id, User.email)).all()",
        "count = session.scalar(select(func.count(User.id)))",
        "ids = select(User.id).where(User.is_active).scalar_subquery()",
        "users = session.scalars(select(User).options(*SKIP_USER_PERMISSIONS)).all()",
        "users = session.query(User).options(selectinload(User.files), *SKIP_USER_PERMISSIONS)",
        "user = session.scalar(select(User).where(User.id == 1))"
        "  # user-permissions: needed (auth check)",
        "# user-permissions: needed (auth check)\n"
        "user = session.scalar(\n    select(User).where(User.id == 1)\n)",
        "tasks = session.scalars(select(ScheduledTask)).all()",
    ],
)
def test_other_use_is_not_flagged(source: str) -> None:
    assert check_user_load_permissions.find_violations(source) == []


def test_a_skip_covers_only_its_own_query_chain() -> None:
    source = (
        "pair = (\n"
        "    session.scalars(select(User).options(*SKIP_USER_PERMISSIONS)).all(),\n"
        "    session.scalars(select(User)).all(),\n"
        ")\n"
    )
    assert check_user_load_permissions.find_violations(source) == [3]


def test_a_load_in_a_match_case_counts_once() -> None:
    source = (
        "match mode:\n"
        "    case _:\n"
        "        users = session.scalars(select(User)).all()\n"
    )
    assert check_user_load_permissions.find_violations(source) == [3]


def test_a_load_in_a_case_guard_counts_once() -> None:
    source = "match mode:\n    case _ if session.scalar(select(User)):\n        pass\n"
    assert check_user_load_permissions.find_violations(source) == [2]


def test_marker_needs_a_reason() -> None:
    source = "user = session.scalar(select(User))  # user-permissions: needed ()\n"
    assert check_user_load_permissions.find_violations(source) == [1]


def test_a_new_load_fails_against_the_baseline(tmp_path: Path) -> None:
    for root in check_user_load_permissions.SCAN_ROOTS:
        (tmp_path / root).mkdir(parents=True, exist_ok=True)
    target = tmp_path / _FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    baseline = tmp_path / "baseline.txt"
    target.write_text("user = session.scalar(select(User))\n")
    baseline.write_text(f"{_FILE} 1\n")
    argv = ["--baseline", str(baseline)]
    assert check_user_load_permissions.main(argv, repo_root=tmp_path) == 0

    target.write_text(
        "user = session.scalar(select(User))\nall_users = session.query(User).all()\n"
    )
    assert check_user_load_permissions.main(argv, repo_root=tmp_path) == 1

    target.write_text(
        "user = session.scalar(select(User))\n"
        "all_users = session.query(User).options(*SKIP_USER_PERMISSIONS).all()\n"
    )
    assert check_user_load_permissions.main(argv, repo_root=tmp_path) == 0
