"""Builds an email from blocks: the HTML from the templates, with every style
rule copied onto the elements, and the plain text beside it."""

import base64
from collections.abc import Mapping, Sequence
from functools import cache

import css_inline

from onyx.server.features.email_layout.blocks import Block
from onyx.server.features.email_layout.branding import onyx_branding
from onyx.server.features.email_layout.footer import footer_lines, footer_text
from onyx.server.features.email_layout.models import Branding, Footer, RenderedEmail
from onyx.server.features.email_layout.template_env import render_template

# Email clients ignore most <style> rules, so each rule goes into the style
# attribute of the elements it matches. Blocks marked data-css-inline="keep"
# (dark mode, the web font) stay as they are.
_inliner = css_inline.CSSInliner(keep_style_tags=False, load_remote_stylesheets=False)


def render_email(
    branding: Branding,
    subject: str,
    heading: str,
    blocks: Sequence[Block],
    fields: Mapping[str, str],
    footer: Footer,
    preheader: str = "",
) -> RenderedEmail:
    """Fills ``{placeholders}`` in the subject, heading, preheader and blocks
    from ``fields``, plus ``{app}`` with the branding's name, and lays the
    email out."""
    fields = {"app": branding.name, **fields}
    heading_text = heading.format_map(fields)
    html = render_template(
        "base.html.j2",
        heading=heading_text,
        preheader=preheader.format_map(fields),
        blocks=[block.as_html(fields) for block in blocks],
        footer=footer_lines(footer),
        branding=branding,
    )
    text = "\n\n".join(
        [
            heading_text,
            *(block.as_text(fields) for block in blocks),
            footer_text(footer),
        ]
    )
    return RenderedEmail(
        subject=subject.format_map(fields),
        text=text + "\n",
        html=_inliner.inline(html),
        images=branding.images(),
        unsubscribe_url=footer.unsubscribe_url,
    )


@cache
def render_page(heading: str, message: str, button: str | None = None) -> str:
    """A small web page in the look of the emails, such as the unsubscribe
    screens. ``button`` adds a form that posts back to the same address."""
    branding = onyx_branding()
    return render_template(
        "page.html.j2",
        heading=heading,
        message=message,
        button=button,
        logo_light=_data_url(branding.logo_light),
        logo_dark=_data_url(branding.logo_dark or branding.logo_light),
        logo_size=branding.logo_size,
    )


def _data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode()
