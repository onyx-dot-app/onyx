"""The name and logo at the top of an email."""

import io
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, ConfigDict

from onyx.configs.constants import ONYX_DEFAULT_APPLICATION_NAME
from onyx.server.runtime.onyx_runtime import OnyxRuntime
from onyx.utils.variable_functionality import fetch_versioned_implementation
from shared_configs.configs import MULTI_TENANT

# The Onyx mark and wordmark, rendered from Opal by web/tools/email-logos.tsx.
_IMAGES = Path(__file__).resolve().parents[4] / "static" / "images"
_WORDMARK_LIGHT = (_IMAGES / "email-logo-light.png").read_bytes()
_WORDMARK_DARK = (_IMAGES / "email-logo-dark.png").read_bytes()
_WORDMARK_HEIGHT_PX = 24
_CUSTOM_LOGO_HEIGHT_PX = 40

LOGO_LIGHT_CID = "logo-light.png"
LOGO_DARK_CID = "logo-dark.png"


class Branding(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    logo_light: bytes
    # Only the Onyx wordmark has a version for dark mode.
    logo_dark: bytes | None = None

    @property
    def wordmark(self) -> bool:
        """The Onyx wordmark shows alone; any other logo has the name beside it."""
        return self.logo_dark is not None

    @property
    def logo_size(self) -> tuple[int, int]:
        """Width and height to show the logo at. Outlook needs both."""
        height = _WORDMARK_HEIGHT_PX if self.wordmark else _CUSTOM_LOGO_HEIGHT_PX
        with Image.open(io.BytesIO(self.logo_light)) as image:
            width = round(image.width * height / image.height)
        return width, height

    def images(self) -> tuple[tuple[str, bytes], ...]:
        """The images to attach, by the content ID the HTML refers to."""
        if self.logo_dark is None:
            return ((LOGO_LIGHT_CID, self.logo_light),)
        return (LOGO_LIGHT_CID, self.logo_light), (LOGO_DARK_CID, self.logo_dark)


ONYX_BRANDING = Branding(
    name=ONYX_DEFAULT_APPLICATION_NAME,
    logo_light=_WORDMARK_LIGHT,
    logo_dark=_WORDMARK_DARK,
)


def workspace_name_and_custom_logo() -> tuple[str, bool]:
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


def load_branding() -> Branding:
    """The Onyx wordmark, or the workspace's own name and logo when an admin set
    them. On multi-tenant a signed-out request cannot read a workspace, so every
    email there carries the Onyx wordmark."""
    if MULTI_TENANT:
        return ONYX_BRANDING
    name, custom_logo = workspace_name_and_custom_logo()
    if name == ONYX_DEFAULT_APPLICATION_NAME and not custom_logo:
        return ONYX_BRANDING
    logo = OnyxRuntime.get_emailable_logo(workspace_branding=custom_logo).data
    return Branding(name=name, logo_light=logo)
