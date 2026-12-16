import pytest

from onyx.configs.app_configs import _load_password_auth_enabled


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("true", True),
        ("TRUE", True),
        ("1", True),
        ("false", False),
        (" False ", False),
        ("0", False),
        ("off-by-typo", False),
    ],
)
def test_password_auth_enabled_env(
    monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: bool | None
) -> None:
    if raw is None:
        monkeypatch.delenv("PASSWORD_AUTH_ENABLED", raising=False)
    else:
        monkeypatch.setenv("PASSWORD_AUTH_ENABLED", raw)
    assert _load_password_auth_enabled() is expected
