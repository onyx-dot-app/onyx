"""The generated email tokens are the design tokens flattened for email clients."""

import re

from onyx.server.features.email_layout import _tokens


def test_colours_with_alpha_are_flattened_over_what_they_sit_on() -> None:
    # text-05 is black at e5 over the white card; text-inverted-05 is white at
    # f2 over the ink button; the dark card is a solid tint.
    assert _tokens.LIGHT["heading"] == "#1a1a1a"
    assert _tokens.LIGHT["button_text"] == "#f3f3f3"
    assert _tokens.DARK["card"] == "#19191e"


def test_light_and_dark_have_the_same_opaque_roles() -> None:
    assert _tokens.LIGHT.keys() == _tokens.DARK.keys()
    for colour in (*_tokens.LIGHT.values(), *_tokens.DARK.values()):
        assert re.fullmatch(r"#[0-9a-f]{6}", colour)


def test_the_font_stack_falls_back_to_familiar_fonts_before_the_generic() -> None:
    assert _tokens.FONT.startswith("'Hanken Grotesk'")
    assert _tokens.FONT.endswith("Helvetica, Arial, sans-serif")
    assert '"' not in _tokens.FONT
