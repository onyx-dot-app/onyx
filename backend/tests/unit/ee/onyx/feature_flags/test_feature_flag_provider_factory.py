"""Tests for the feature flag providers and the factory that picks one. The
PostHog client is a stub."""

from unittest.mock import MagicMock
from uuid import UUID

import pytest

from ee.onyx.feature_flags import factory as ee_factory_module
from ee.onyx.feature_flags import posthog_provider as posthog_provider_module
from ee.onyx.feature_flags.posthog_provider import PostHogFeatureFlagProvider
from onyx.feature_flags import factory as factory_module
from onyx.feature_flags.interface import FeatureFlagProvider, NoOpFeatureFlagProvider

_USER_ID = UUID("79a75f76-6b63-43ee-b04c-a0c6806900bd")


class TestNoOpFeatureFlagProvider:
    """Tests for the no-op feature flag provider."""

    def test_always_returns_false(self) -> None:
        """No-op provider should always return False."""
        provider = NoOpFeatureFlagProvider()

        assert provider.feature_enabled("another-flag", _USER_ID) is False

    def test_variant_for_tenant_always_returns_none(self) -> None:
        provider = NoOpFeatureFlagProvider()

        assert provider.feature_variant_for_tenant("another-flag", "tenant_dev") is None


class TestPostHogFeatureFlagProviderVariantForTenant:
    """Tests for `PostHogFeatureFlagProvider.feature_variant_for_tenant` —
    the deployment-wide (not per-user) lookup, keyed on tenant_id."""

    def test_returns_none_when_posthog_unconfigured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(posthog_provider_module, "posthog", None)
        provider = PostHogFeatureFlagProvider()

        assert provider.feature_variant_for_tenant("some-flag", "tenant_dev") is None

    def test_returns_variant_from_posthog(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_posthog = MagicMock()
        mock_posthog.get_feature_flag.return_value = "none"
        monkeypatch.setattr(posthog_provider_module, "posthog", mock_posthog)
        provider = PostHogFeatureFlagProvider()

        assert provider.feature_variant_for_tenant("some-flag", "tenant_dev") == "none"
        mock_posthog.get_feature_flag.assert_called_once_with(
            "some-flag", "tenant_dev", person_properties={"tenant_id": "tenant_dev"}
        )

    def test_returns_none_on_posthog_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Errors fail closed: the caller falls back to its safe default."""
        mock_posthog = MagicMock()
        mock_posthog.get_feature_flag.side_effect = RuntimeError("boom")
        monkeypatch.setattr(posthog_provider_module, "posthog", mock_posthog)
        provider = PostHogFeatureFlagProvider()

        assert provider.feature_variant_for_tenant("some-flag", "tenant_dev") is None


class TestPostHogFeatureFlagProviderFeatureEnabled:
    """Tests for `PostHogFeatureFlagProvider.feature_enabled`, the per-user
    lookup."""

    @pytest.mark.parametrize(
        "answer, expected", [(True, True), (False, False), (None, False)]
    )
    def test_returns_the_answer_of_posthog(
        self, monkeypatch: pytest.MonkeyPatch, answer: bool | None, expected: bool
    ) -> None:
        mock_posthog = MagicMock()
        mock_posthog.feature_enabled.return_value = answer
        monkeypatch.setattr(posthog_provider_module, "posthog", mock_posthog)
        properties = {"tenant_id": "tenant_dev"}

        enabled = PostHogFeatureFlagProvider().feature_enabled(
            "some-flag", _USER_ID, properties
        )

        assert enabled is expected
        mock_posthog.feature_enabled.assert_called_once_with(
            "some-flag", str(_USER_ID), person_properties=properties
        )

    def test_returns_false_on_posthog_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_posthog = MagicMock()
        mock_posthog.feature_enabled.side_effect = RuntimeError("boom")
        monkeypatch.setattr(posthog_provider_module, "posthog", mock_posthog)

        assert (
            PostHogFeatureFlagProvider().feature_enabled("some-flag", _USER_ID) is False
        )
        mock_posthog.feature_enabled.assert_called_once()

    def test_returns_false_when_posthog_unconfigured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(posthog_provider_module, "posthog", None)

        assert (
            PostHogFeatureFlagProvider().feature_enabled("some-flag", _USER_ID) is False
        )


@pytest.mark.usefixtures("enable_ee")
@pytest.mark.parametrize(
    "multi_tenant, dev_mode, posthog_configured, expected",
    [
        (True, False, True, PostHogFeatureFlagProvider),
        (False, True, True, PostHogFeatureFlagProvider),
        (False, False, True, NoOpFeatureFlagProvider),
        (True, False, False, NoOpFeatureFlagProvider),
        (False, True, False, NoOpFeatureFlagProvider),
    ],
    ids=["cloud", "dev", "self-hosted", "cloud-no-client", "dev-no-client"],
)
def test_factory_picks_the_provider_of_the_deployment(
    monkeypatch: pytest.MonkeyPatch,
    multi_tenant: bool,
    dev_mode: bool,
    posthog_configured: bool,
    expected: type[FeatureFlagProvider],
) -> None:
    monkeypatch.setattr(factory_module, "MULTI_TENANT", multi_tenant)
    monkeypatch.setattr(factory_module, "DEV_MODE", dev_mode)
    monkeypatch.setattr(
        ee_factory_module, "posthog", MagicMock() if posthog_configured else None
    )

    assert type(factory_module.get_default_feature_flag_provider()) is expected
