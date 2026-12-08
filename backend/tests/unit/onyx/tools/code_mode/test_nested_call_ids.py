"""The IDs of a program's calls, which place each call's approval request."""

import pytest

from onyx.tools.tool_implementations.code_mode.models import (
    nested_call_id,
    nested_call_index,
)


@pytest.mark.parametrize("index", [0, 1, 12])
def test_a_program_call_id_gives_back_its_index(index: int) -> None:
    assert nested_call_index("toolu_1", nested_call_id("toolu_1", index)) == index


@pytest.mark.parametrize(
    "call_id",
    [
        "toolu_1",
        "toolu_2:0",
        "toolu_1:",
        "toolu_1:x",
        "toolu_1:-1",
        "send-call",
    ],
)
def test_another_call_has_no_index_in_the_program(call_id: str) -> None:
    assert nested_call_index("toolu_1", call_id) is None
