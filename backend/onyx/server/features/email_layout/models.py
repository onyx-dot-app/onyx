"""The data an email is built from and built into."""

import io

from PIL import Image
from pydantic import BaseModel, ConfigDict

_WORDMARK_HEIGHT_PX = 24
# An uploaded logo fits inside this box, so a tall or a wide one stays visible
# and inside the card.
_CUSTOM_LOGO_MAX_HEIGHT_PX = 40
_CUSTOM_LOGO_MAX_WIDTH_PX = 200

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
        with Image.open(io.BytesIO(self.logo_light)) as image:
            width, height = image.size
        if self.wordmark:
            scale = _WORDMARK_HEIGHT_PX / height
        else:
            scale = min(
                _CUSTOM_LOGO_MAX_HEIGHT_PX / height, _CUSTOM_LOGO_MAX_WIDTH_PX / width
            )
        return max(1, round(width * scale)), max(1, round(height * scale))

    def images(self) -> tuple[tuple[str, bytes], ...]:
        """The images to attach, by the content ID the HTML refers to."""
        if self.logo_dark is None:
            return ((LOGO_LIGHT_CID, self.logo_light),)
        return (LOGO_LIGHT_CID, self.logo_light), (LOGO_DARK_CID, self.logo_dark)


class Footer(BaseModel):
    model_config = ConfigDict(frozen=True)

    recipient: str
    # Why the person got the email. ``{recipient}`` is filled with their address.
    reason: str
    # Where the person stops emails like this one; None for an email they
    # cannot stop.
    unsubscribe_url: str | None = None


class RenderedEmail(BaseModel):
    subject: str
    text: str
    html: str
    # (content ID, PNG bytes) for each image the HTML shows.
    images: tuple[tuple[str, bytes], ...]
    # The footer's unsubscribe link, which the sender also puts in the
    # one-click unsubscribe headers.
    unsubscribe_url: str | None = None
