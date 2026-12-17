"""Emails carry the Onyx wordmark unless the workspace set its own name or
logo, or there is no workspace to read."""

from unittest.mock import MagicMock

import pytest

from onyx.server.features.email_layout import branding
from onyx.server.features.email_layout.branding import load_branding, onyx_branding


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    settings = MagicMock(application_name="Onyx", use_custom_logo=False)
    monkeypatch.setattr(branding, "MULTI_TENANT", False)
    monkeypatch.setattr(
        branding, "fetch_versioned_implementation", lambda *_: lambda: settings
    )
    monkeypatch.setattr(
        branding.OnyxRuntime,
        "get_emailable_logo",
        lambda workspace_branding: MagicMock(
            data=f"logo:{workspace_branding}".encode()
        ),
    )
    return settings


def test_signed_out_on_multi_tenant_it_is_the_wordmark(
    monkeypatch: pytest.MonkeyPatch, settings: MagicMock
) -> None:
    settings.application_name = "Acme"
    monkeypatch.setattr(branding, "MULTI_TENANT", True)

    assert load_branding(signed_out=True) is onyx_branding()
    assert load_branding().name == "Acme"


def test_signed_out_on_single_tenant_reads_the_workspace(settings: MagicMock) -> None:
    settings.application_name = "Acme"

    assert load_branding(signed_out=True).name == "Acme"


def test_the_default_name_and_logo_give_the_wordmark(settings: MagicMock) -> None:
    assert load_branding() is onyx_branding()
    assert settings.application_name == "Onyx"


def test_a_custom_name_keeps_the_onyx_mark_beside_it(settings: MagicMock) -> None:
    settings.application_name = "Acme"

    loaded = load_branding()

    assert (loaded.name, loaded.wordmark, loaded.logo_dark) == ("Acme", False, None)
    assert loaded.logo_light == b"logo:False"


def test_an_uploaded_logo_is_used(settings: MagicMock) -> None:
    settings.use_custom_logo = True

    loaded = load_branding()

    assert (loaded.name, loaded.wordmark) == ("Onyx", False)
    assert loaded.logo_light == b"logo:True"


def test_the_wordmark_has_a_dark_version() -> None:
    assert onyx_branding().wordmark
    assert onyx_branding().logo_dark is not None
    assert onyx_branding().logo_size == (84, 24)
