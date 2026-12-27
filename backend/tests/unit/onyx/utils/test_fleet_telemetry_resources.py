"""Process resource reads from a fake cgroup filesystem."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from onyx.utils import fleet_telemetry_resources as resources
from tests.utils.fleet_telemetry import make_sender


@pytest.fixture
def cgroup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Reads of /sys/fs/cgroup go to a temporary directory."""
    root = tmp_path / "cgroup"
    root.mkdir()
    monkeypatch.setattr(
        resources, "Path", lambda path: root / Path(path).relative_to("/sys/fs/cgroup")
    )
    monkeypatch.setattr(resources, "_last_cpu", None)
    return root


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now: list[float] = [100.0]
    monkeypatch.setattr(resources, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def _write_cpu(root: Path, usage_usec: int, waited_usec: int | None) -> None:
    (root / "cpu.stat").write_text(f"usage_usec {usage_usec}\nthrottled_usec 0\n")
    (root / "cpu.max").write_text("max 100000\n")
    if waited_usec is not None:
        (root / "cpu.pressure").write_text(
            f"some avg10=1.00 avg60=1.00 avg300=1.00 total={waited_usec}\n"
            "full avg10=0.00 avg60=0.00 avg300=0.00 total=99000000\n"
        )


def test_cpu_pressure_is_the_share_of_the_interval_spent_waiting(
    cgroup: Path, clock: list[float]
) -> None:
    sender = make_sender()
    _write_cpu(cgroup, usage_usec=1_000_000, waited_usec=4_000_000)
    resources.collect_process_resource(sender)
    clock[0] += 10
    _write_cpu(cgroup, usage_usec=6_000_000, waited_usec=7_000_000)
    resources.collect_process_resource(sender)

    first, second = [event["data"] for event in sender._take_batch()]
    assert first["cpu_pressure"] is None
    assert second["cpu_limit_cores"] is None
    assert second["cpu_cores"] == pytest.approx(0.5)
    assert second["cpu_pressure"] == pytest.approx(0.3)


def test_cpu_pressure_is_none_without_a_pressure_file(
    cgroup: Path, clock: list[float]
) -> None:
    sender = make_sender()
    _write_cpu(cgroup, usage_usec=1_000_000, waited_usec=None)
    resources.collect_process_resource(sender)
    clock[0] += 10
    _write_cpu(cgroup, usage_usec=6_000_000, waited_usec=None)
    resources.collect_process_resource(sender)

    data = sender._take_batch()[-1]["data"]
    assert data["cpu_cores"] == pytest.approx(0.5)
    assert "cpu_pressure" in data and data["cpu_pressure"] is None
