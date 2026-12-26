"""The name and logo at the top of an email."""

from functools import cache
from pathlib import Path

from onyx.configs.constants import ONYX_DEFAULT_APPLICATION_NAME
from onyx.server.features.email_layout.models import Branding
from onyx.server.runtime.onyx_runtime import OnyxRuntime
from onyx.utils.variable_functionality import fetch_versioned_implementation
from shared_configs.configs import MULTI_TENANT

# The Onyx mark and wordmark, rendered from Opal by web/tools/email-logos.tsx.
_IMAGES = Path(__file__).resolve().parents[4] / "static" / "images"


@cache
def onyx_branding() -> Branding:
    """The Onyx wordmark in its light and dark versions, read on first use."""
    return Branding(
        name=ONYX_DEFAULT_APPLICATION_NAME,
        logo_light=(_IMAGES / "email-logo-light.png").read_bytes(),
        logo_dark=(_IMAGES / "email-logo-dark.png").read_bytes(),
    )


def _workspace_name_and_custom_logo() -> tuple[str, bool]:
    """The name an admin gave the deployment, or the default, and whether it
    uses an uploaded logo."""
    try:
        settings = fetch_versioned_implementation(
            "onyx.server.enterprise_settings.store", "load_runtime_settings"
        )()
    except ModuleNotFoundError:
        return ONYX_DEFAULT_APPLICATION_NAME, False
    return (
        settings.application_name or ONYX_DEFAULT_APPLICATION_NAME,
        settings.use_custom_logo,
    )


def load_branding(*, signed_out: bool = False) -> Branding:
    """The Onyx wordmark, or the workspace's own name and logo when an admin set
    them. ``signed_out`` is for an email that may go where no workspace can be
    read: on multi-tenant it always carries the Onyx wordmark."""
    if signed_out and MULTI_TENANT:
        return onyx_branding()
    name, custom_logo = _workspace_name_and_custom_logo()
    if name == ONYX_DEFAULT_APPLICATION_NAME and not custom_logo:
        return onyx_branding()
    logo = OnyxRuntime.get_emailable_logo(workspace_branding=custom_logo).data
    return Branding(name=name, logo_light=logo)
