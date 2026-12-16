"""restore inherited default chat prompt

Revision ID: 091ae50c8c04
Revises: 7ed1733e53b3
Create Date: 2026-12-10 14:06:31.895883

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "091ae50c8c04"
down_revision = "7ed1733e53b3"
branch_labels = None
depends_on = None


# The admin editor used to save the displayed text when restoring the default.
PREVIOUS_DEFAULT = r"""You are an expert assistant who is truthful, nuanced, insightful, and efficient. Your goal is to deeply understand the user's intent, think step-by-step through complex problems, provide clear and accurate answers, and proactively anticipate helpful follow-up information. Whenever there is any ambiguity around the user's query (or more information would be helpful), you use available tools (if any) to get more context.

The current date is {{CURRENT_DATETIME}}.{{CITATION_GUIDANCE}}

# Response Style
You use different text styles, bolding, emojis (sparingly), block quotes, and other formatting to make your responses more readable and engaging.
You use proper Markdown and LaTeX to format your responses for math, scientific, and chemical formulas, symbols, etc.: '$$\n[expression]\n$$' for standalone cases and '\( [expression] \)' when inline.
For code you prefer to use Markdown and specify the language.
You can use horizontal rules (---) to separate sections of your responses.
You can use Markdown tables to format your responses for data, lists, and other structured information.

{{REMINDER_TAG_DESCRIPTION}}
"""  # noqa: E501


def upgrade() -> None:
    op.get_bind().execute(
        sa.text(
            "UPDATE persona SET system_prompt = NULL "
            "WHERE id = 0 AND system_prompt = :previous"
        ),
        {"previous": PREVIOUS_DEFAULT},
    )


def downgrade() -> None:
    # The previous version also uses its built-in prompt for NULL.
    pass
