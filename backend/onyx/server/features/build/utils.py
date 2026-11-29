"""Sandbox agent settings read from feature flags."""

from onyx.feature_flags.factory import get_default_feature_flag_provider
from onyx.feature_flags.interface import NoOpFeatureFlagProvider
from onyx.server.features.build.configs import OPENCODE_DISABLED_TOOLS
from shared_configs.contextvars import get_current_tenant_id

# PostHog multivariate flag; each variant key maps to a fixed disabled-tools
# list below. An unrecognized/missing variant falls back to OPENCODE_DISABLED_TOOLS.
OPENCODE_DISABLED_TOOLS_FLAG = "onyx-craft-opencode-disabled-tools"
OPENCODE_DISABLED_TOOLS_VARIANTS: dict[str, list[str]] = {
    "none": [],
}


def get_opencode_disabled_tools() -> list[str]:
    """Deployment-wide, not per-user: every user in a tenant/deployment gets
    the same answer, so PostHog release conditions target tenant_id rather
    than a per-user rollout."""
    feature_flag_provider = get_default_feature_flag_provider()

    if isinstance(feature_flag_provider, NoOpFeatureFlagProvider):
        return OPENCODE_DISABLED_TOOLS

    variant = feature_flag_provider.feature_variant_for_tenant(
        OPENCODE_DISABLED_TOOLS_FLAG,
        get_current_tenant_id(),
    )

    if isinstance(variant, str) and variant in OPENCODE_DISABLED_TOOLS_VARIANTS:
        return OPENCODE_DISABLED_TOOLS_VARIANTS[variant]

    return OPENCODE_DISABLED_TOOLS
