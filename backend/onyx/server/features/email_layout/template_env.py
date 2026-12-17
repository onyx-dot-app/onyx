"""The Jinja environment that renders the email templates."""

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape
from markupsafe import Markup

from onyx.server.features.email_layout import _tokens
from onyx.server.features.email_layout.branding import LOGO_DARK_CID, LOGO_LIGHT_CID

_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=select_autoescape(["j2"]),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    # The templates ship with the code, so they never change while it runs.
    auto_reload=False,
)

# c and d are the light and dark colours by role, t the text presets, font the
# font stack. The stack is a generated constant with quotes, which autoescaping
# inside <style> would break, so it goes in as markup.
_GLOBALS: dict[str, object] = {
    "c": _tokens.LIGHT,
    "d": _tokens.DARK,
    "t": _tokens.TEXT,
    "font": Markup(_tokens.FONT),  # noqa: S704
    "logo_light_cid": LOGO_LIGHT_CID,
    "logo_dark_cid": LOGO_DARK_CID,
}


def render_template(name: str, **params: Any) -> Markup:
    """Renders ``templates/<name>``. Values are escaped unless they are markup,
    and a missing value raises."""
    # Autoescaping escaped every value while rendering.
    html = _env.get_template(name, globals=_GLOBALS).render(**params)
    return Markup(html)  # noqa: S704


def render_block(name: str, **params: Any) -> Markup:
    return render_template(f"blocks/{name}.html.j2", **params)
