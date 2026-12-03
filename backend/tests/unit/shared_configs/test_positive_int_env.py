import pytest

from shared_configs.configs import _positive_int_env_or_none


def test_unset_and_empty_values_are_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOME_COUNT", raising=False)
    assert _positive_int_env_or_none("SOME_COUNT") is None
    monkeypatch.setenv("SOME_COUNT", "")
    assert _positive_int_env_or_none("SOME_COUNT") is None


def test_positive_value_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_COUNT", "4")
    assert _positive_int_env_or_none("SOME_COUNT") == 4


@pytest.mark.parametrize("raw", ["0", "-2", "many", "1.5"])
def test_bad_value_is_logged_and_is_none(
    raw: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SOME_COUNT", raw)
    assert _positive_int_env_or_none("SOME_COUNT") is None
    assert f"SOME_COUNT={raw!r} is not a positive integer" in caplog.text
