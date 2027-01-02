import pytest

from onyx.db.plugin import viewer_reads_version


@pytest.mark.parametrize(
    ("version_number", "held_back", "runs_version_number", "reads"),
    [
        (3, False, 3, True),
        (3, True, 3, True),
        (2, False, 3, True),
        (2, True, 3, False),
        (4, False, 3, False),
        (1, False, None, False),
    ],
)
def test_viewer_reads_run_version_and_earlier_reviewed_ones(
    version_number: int,
    held_back: bool,
    runs_version_number: int | None,
    reads: bool,
) -> None:
    assert viewer_reads_version(version_number, held_back, runs_version_number) is reads
