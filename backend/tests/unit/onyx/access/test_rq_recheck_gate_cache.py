"""The cache of the personal index re-check gate: a reader whose database read
is older than a write that marked the tenant cannot cache False over it."""

from unittest.mock import MagicMock, patch

from onyx.access import personal_index_gate as gate
from tests.unit.fakes import FakeCache


def test_a_stale_false_read_does_not_replace_a_marked_true() -> None:
    cache = FakeCache()
    session = MagicMock()

    def read_then_writer_marks(_session: object) -> bool:
        # The reader's read sees no pair. A writer adds one and marks the
        # tenant before the reader caches its answer.
        gate.mark_personal_index_recheck_needed()
        return False

    with (
        patch.object(gate, "get_cache_backend", return_value=cache),
        patch.object(
            gate,
            "any_pair_or_connector_needs_recheck",
            side_effect=read_then_writer_marks,
        ),
    ):
        assert not gate.personal_index_recheck_needed(session)
        assert gate.personal_index_recheck_needed(session)


def test_a_mark_replaces_a_cached_false() -> None:
    cache = FakeCache()
    with (
        patch.object(gate, "get_cache_backend", return_value=cache),
        patch.object(
            gate, "any_pair_or_connector_needs_recheck", return_value=False
        ) as read,
    ):
        assert not gate.personal_index_recheck_needed(MagicMock())
        gate.mark_personal_index_recheck_needed()
        assert gate.personal_index_recheck_needed(MagicMock())
    read.assert_called_once()
