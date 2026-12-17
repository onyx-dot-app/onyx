"""The foot of every email: why the person got it, where to get help, and who
sent it."""

from markupsafe import Markup
from pydantic import BaseModel, ConfigDict

from onyx.configs.app_configs import (
    EMAIL_HELP_URL,
    EMAIL_PRIVACY_URL,
    EMAIL_SENDER_IDENTITY,
)

_SEPARATOR = Markup("&nbsp;&nbsp;·&nbsp;&nbsp;")


class Footer(BaseModel):
    model_config = ConfigDict(frozen=True)

    recipient: str
    # Why the person got the email. ``{recipient}`` is filled with their address.
    reason: str


def _parts(footer: Footer) -> tuple[str, list[tuple[str, str]], str]:
    """The reason, the (label, url) links and the sender line; an empty part
    is left out of the footer."""
    links = [("Help", EMAIL_HELP_URL), ("Privacy", EMAIL_PRIVACY_URL)]
    return (
        footer.reason.format(recipient=footer.recipient),
        [(label, url) for label, url in links if url],
        EMAIL_SENDER_IDENTITY,
    )


def footer_lines(footer: Footer) -> list[Markup]:
    """The footer as escaped HTML lines."""
    reason, links, sender = _parts(footer)
    lines = [Markup.escape(reason)] if reason else []
    if links:
        lines.append(
            _SEPARATOR.join(
                Markup('<a href="{}">{}</a>').format(url, label) for label, url in links
            )
        )
    if sender:
        lines.append(Markup.escape(sender))
    return lines


def footer_text(footer: Footer) -> str:
    """The footer as plain text, each link as ``Label: url``."""
    reason, links, sender = _parts(footer)
    lines = [reason, *(f"{label}: {url}" for label, url in links), sender]
    return "\n".join(line for line in lines if line)
