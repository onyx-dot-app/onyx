import pytest

from onyx.configs.app_configs import _load_founder_calendar_link


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ""),
        ("", ""),
        (" https://cal.com/onyx/15min ", "https://cal.com/onyx/15min"),
        ("http://cal.example.com/x", "http://cal.example.com/x"),
        ("javascript:alert(1)", ""),
        ("cal.com/onyx", ""),
        ("https://", ""),
        ("https://[cal.com/onyx", ""),
        ("https://:443/15min", ""),
        ("https://cal.com:notaport/x", ""),
        ("https://cal.com:8443/x", "https://cal.com:8443/x"),
    ],
)
def test_only_a_web_link_is_kept(
    monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: str
) -> None:
    if raw is None:
        monkeypatch.delenv("FOUNDER_CALENDAR_LINK", raising=False)
    else:
        monkeypatch.setenv("FOUNDER_CALENDAR_LINK", raw)

    assert _load_founder_calendar_link() == expected
