from model_server.utils import resolve_torch_num_threads


def test_cpu_limit_below_torch_default_sets_the_count() -> None:
    assert resolve_torch_num_threads(torch_default=8, cpu_limit=3) == (
        3,
        "cgroup CPU limit",
    )


def test_cpu_limit_above_torch_default_keeps_default() -> None:
    assert resolve_torch_num_threads(torch_default=4, cpu_limit=6) == (
        4,
        "torch default",
    )


def test_cpu_limit_equal_to_torch_default_keeps_default() -> None:
    assert resolve_torch_num_threads(torch_default=4, cpu_limit=4) == (
        4,
        "torch default",
    )


def test_no_cpu_limit_uses_torch_default() -> None:
    assert resolve_torch_num_threads(torch_default=8, cpu_limit=None) == (
        8,
        "torch default",
    )
