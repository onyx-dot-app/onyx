"""The widget tools' shape in each tool family. The families differ only in
the guide's name; the `show_widget` description names the guide of its
family."""

from collections.abc import Mapping
from typing import Final, NamedTuple

from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.constants import (
    READ_ME_TOOL_NAME,
    READ_WIDGET_GUIDE_TOOL_NAME,
)

WIDGET_GUIDE_DESCRIPTION: Final = """\
An internal setup step, without mentioning it to the user. Call it before \
your first show_widget with the modules of every visual you plan; call it \
again only for a new module. Its result is for you: continue your reply \
where you left off. It returns the guide for drawing visuals in this chat, \
with a part for each module that you request:
- diagram: flowcharts, architecture and process diagrams in SVG.
- mockup: UI screens and layouts.
- interactive: calculators, simulations and small tools with controls.
- chart: charts, stat tiles and dashboards with Chart.js.
- data_viz: choosing a data form; custom data visuals with D3.
- art: illustrations, patterns and generative art.
- elicitation: forms that collect the user's input as their next message."""

SHOW_WIDGET_DESCRIPTION: Final = """\
Shows a visual inline in the answer: a chart, a diagram, a mockup, an \
interactive tool, art, or a form that collects input. The visual fills the \
width of the chat column, its height follows its content, and it draws in as \
you write it; scripts run after the code finishes streaming. Code that is \
one <svg> root element is an SVG drawing; other code is an HTML fragment \
with its own styles and scripts. Keep the background transparent, with no \
outer side padding. A global sendPrompt(text) sends a message to the chat \
as the user, when the user clicks.
Call {guide} first, with the modules that you use.
A mermaid code block is the quickest way to draw a flowchart, a sequence, a \
timeline or a state diagram, and the reader can copy and edit its source. \
show_widget suits data charts, diagrams with a custom layout, mockups, art \
and interactive visuals."""


class WidgetShape(NamedTuple):
    """How one tool family names the widget guide; the arguments and
    behavior of both tools are the same in every shape."""

    guide_name: str
    # The show_widget description, which names this shape's guide.
    show_description: str


WIDGET_SHAPES: Mapping[ToolFamily, WidgetShape] = {
    family: WidgetShape(
        guide_name=guide_name,
        show_description=SHOW_WIDGET_DESCRIPTION.format(guide=guide_name),
    )
    for family, guide_name in (
        (ToolFamily.CLAUDE, READ_ME_TOOL_NAME),
        (ToolFamily.OPENAI, READ_WIDGET_GUIDE_TOOL_NAME),
    )
}
WIDGET_GUIDE_TOOL_NAMES = frozenset(
    shape.guide_name for shape in WIDGET_SHAPES.values()
)
