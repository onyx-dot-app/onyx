import sys

from onyx.utils.object_size_check import deep_getsizeof


class _Node:
    def __init__(self) -> None:
        self.itself = self
        self.text = "x" * 10_000


def test_counts_each_key_and_value_one_time() -> None:
    key, value = "k" * 1000, "v" * 1000

    assert deep_getsizeof({key: [value, value]}) == sum(
        map(sys.getsizeof, ({key: None}, [value, value], key, value))
    )


def test_counts_what_an_object_with_a_cycle_holds() -> None:
    assert deep_getsizeof(_Node()) > 10_000
