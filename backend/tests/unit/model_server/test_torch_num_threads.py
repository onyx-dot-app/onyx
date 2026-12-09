import pytest

from model_server.utils import resolve_torch_num_threads


def test_configured_value_below_default_and_limit_applies() -> None:
    assert resolve_torch_num_threads(configured=2, torch_default=8, cpu_limit=4) == (
        2,
        "MODEL_SERVER_NUM_THREADS",
    )


def test_configured_value_applies_without_limit() -> None:
    assert resolve_torch_num_threads(configured=3, torch_default=8, cpu_limit=None) == (
        3,
        "MODEL_SERVER_NUM_THREADS",
    )


def test_cpu_limit_caps_configured_value() -> None:
    assert resolve_torch_num_threads(configured=6, torch_default=8, cpu_limit=3) == (
        3,
        "cgroup CPU limit",
    )


def test_torch_default_caps_configured_value() -> None:
    assert resolve_torch_num_threads(configured=6, torch_default=4, cpu_limit=None) == (
        4,
        "torch default",
    )


def test_cpu_limit_caps_torch_default() -> None:
    assert resolve_torch_num_threads(configured=0, torch_default=8, cpu_limit=3) == (
        3,
        "cgroup CPU limit",
    )


def test_cpu_limit_above_torch_default_keeps_default() -> None:
    assert resolve_torch_num_threads(configured=0, torch_default=4, cpu_limit=6) == (
        4,
        "torch default",
    )


def test_no_setting_and_no_limit_uses_torch_default() -> None:
    assert resolve_torch_num_threads(configured=0, torch_default=8, cpu_limit=None) == (
        8,
        "torch default",
    )


@pytest.mark.parametrize("configured", [0, -2])
def test_non_positive_setting_is_no_bound(configured: int) -> None:
    assert resolve_torch_num_threads(
        configured=configured, torch_default=8, cpu_limit=None
    ) == (8, "torch default")
