import pytest

from shared_configs.configs import _int_env_or_default, _positive_int_env_or_none


def test_unset_and_empty_values_use_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SOME_LIMIT", raising=False)
    assert _int_env_or_default("SOME_LIMIT", 16) == 16
    monkeypatch.setenv("SOME_LIMIT", "")
    assert _int_env_or_default("SOME_LIMIT", 16) == 16


def test_integer_value_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_LIMIT", "64")
    assert _int_env_or_default("SOME_LIMIT", 16) == 64


def test_bad_value_is_logged_and_uses_the_default(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SOME_LIMIT", "many")
    assert _int_env_or_default("SOME_LIMIT", 16) == 16
    assert "SOME_LIMIT='many' is not an integer" in caplog.text


def test_a_positive_limit_is_used_and_unset_is_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SOME_LIMIT", raising=False)
    assert _positive_int_env_or_none("SOME_LIMIT", 60) == 60
    monkeypatch.setenv("SOME_LIMIT", "30")
    assert _positive_int_env_or_none("SOME_LIMIT", 60) == 30


@pytest.mark.parametrize("raw", ["many", "0", "-5"])
def test_a_bad_limit_is_logged_and_turns_the_limit_off(
    raw: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SOME_LIMIT", raw)
    assert _positive_int_env_or_none("SOME_LIMIT", 60) is None
    assert "is not a positive integer; the limit is off" in caplog.text
