import pytest

from onyx.db.enums import PermissionSyncStatus


@pytest.mark.parametrize(
    ("status", "is_terminal", "is_successful"),
    [
        (PermissionSyncStatus.NOT_STARTED, False, False),
        (PermissionSyncStatus.IN_PROGRESS, False, False),
        (PermissionSyncStatus.SUCCESS, True, True),
        (PermissionSyncStatus.COMPLETED_WITH_ERRORS, True, True),
        (PermissionSyncStatus.CANCELED, True, False),
        (PermissionSyncStatus.FAILED, True, False),
    ],
)
def test_terminal_and_successful_statuses(
    status: PermissionSyncStatus, is_terminal: bool, is_successful: bool
) -> None:
    assert (status.is_terminal(), status.is_successful()) == (
        is_terminal,
        is_successful,
    )
