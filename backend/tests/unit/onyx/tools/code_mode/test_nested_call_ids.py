"""The IDs of a program's calls, which place each call's approval request."""

import pytest

from onyx.tools.tool_implementations.code_mode.models import (
    nested_call_id,
    nested_call_index,
)


@pytest.mark.parametrize(
    ("program_call_id", "index"),
    [("toolu_1", 0), ("toolu_1", 12), ("call:with:colons", 3)],
)
def test_a_program_call_id_gives_back_its_index(
    program_call_id: str, index: int
) -> None:
    assert nested_call_index(nested_call_id(program_call_id, index)) == index


@pytest.mark.parametrize("call_id", ["toolu_1", "toolu_1:", "toolu_1:x", "toolu_1:-1"])
def test_another_id_has_no_index(call_id: str) -> None:
    assert nested_call_index(call_id) is None
