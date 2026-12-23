import pytest

import onyx.auth.users as users
from onyx.auth.users import verify_email_domain, verify_sso_email_domain
from onyx.error_handling.exceptions import OnyxError


def test_verify_email_domain_allows_case_insensitive_match() -> None:
    verify_email_domain("User@EXAMPLE.COM", valid_email_domains=["example.com"])


def test_verify_email_domain_rejects_non_whitelisted_domain() -> None:
    with pytest.raises(OnyxError) as exc:
        verify_email_domain("user@another.com", valid_email_domains=["example.com"])
    assert exc.value.status_code == 400
    assert "Email domain is not valid" in exc.value.detail


def test_verify_email_domain_invalid_email_format() -> None:
    with pytest.raises(OnyxError) as exc:
        verify_email_domain("userexample.com", valid_email_domains=["example.com"])
    assert exc.value.status_code == 400
    assert "Email is not valid" in exc.value.detail


def test_verify_email_domain_rejects_plus_addressing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(users, "MULTI_TENANT", True, raising=False)

    with pytest.raises(OnyxError) as exc:
        verify_email_domain("user+tag@gmail.com", valid_email_domains=[])
    assert exc.value.status_code == 400
    assert "'+'" in exc.value.detail


def test_verify_email_domain_allows_plus_for_onyx_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(users, "MULTI_TENANT", True, raising=False)

    verify_email_domain("user+tag@onyx.app", valid_email_domains=[])


def test_verify_email_domain_rejects_dotted_gmail_on_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(users, "MULTI_TENANT", True, raising=False)

    with pytest.raises(OnyxError) as exc:
        verify_email_domain(
            "first.last@gmail.com",
            valid_email_domains=[],
            is_registration=True,
        )
    assert exc.value.status_code == 400
    assert "'.'" in exc.value.detail


def test_verify_email_domain_dotted_gmail_allowed_when_not_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(users, "MULTI_TENANT", True, raising=False)

    # Existing user signing in — should not be blocked
    verify_email_domain(
        "first.last@gmail.com", valid_email_domains=[], is_registration=False
    )


def test_verify_email_domain_allows_dotted_non_gmail_on_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(users, "MULTI_TENANT", True, raising=False)

    verify_email_domain(
        "first.last@example.com",
        valid_email_domains=[],
        is_registration=True,
    )


def test_verify_email_domain_dotted_gmail_allowed_when_not_cloud(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(users, "MULTI_TENANT", False, raising=False)

    verify_email_domain(
        "first.last@gmail.com",
        valid_email_domains=[],
        is_registration=True,
    )


def test_verify_email_domain_rejects_googlemail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(users, "MULTI_TENANT", True, raising=False)

    with pytest.raises(OnyxError) as exc:
        verify_email_domain("user@googlemail.com", valid_email_domains=[])
    assert exc.value.status_code == 400
    assert "gmail.com" in exc.value.detail


def test_sso_email_must_pass_the_workspace_list_and_the_provider_list() -> None:
    """The workspace list is the outer filter. A provider's list narrows it
    and never widens it. An empty list allows every domain."""

    def check(
        email: str, workspace: tuple[str, ...], provider: list[str] | None
    ) -> None:
        verify_sso_email_domain(
            email, workspace_email_domains=workspace, provider_email_domains=provider
        )

    check("u@a.com", ("a.com",), ["a.com"])
    check("u@a.com", ("a.com",), [])
    check("u@a.com", ("a.com",), None)
    check("u@a.com", (), ["a.com"])
    check("u@a.com", (), [])

    # The provider allows a domain that the workspace does not.
    with pytest.raises(OnyxError):
        check("u@b.com", ("a.com",), ["a.com", "b.com"])
    # An empty provider list does not get around the workspace list.
    with pytest.raises(OnyxError):
        check("u@b.com", ("a.com",), [])
    # The provider allows fewer domains than the workspace.
    with pytest.raises(OnyxError):
        check("u@b.com", ("a.com", "b.com"), ["a.com"])
