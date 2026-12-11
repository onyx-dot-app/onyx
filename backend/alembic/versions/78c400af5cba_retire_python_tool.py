"""Remove the Python tool from the catalog and disabled tool lists.

The Code Interpreter service is gone, so the tool has nothing to run on.

Revision ID: 78c400af5cba
Revises: 651681a57efa
"""

from alembic import op

revision = "78c400af5cba"
down_revision = "651681a57efa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        WITH retired AS (SELECT id FROM tool WHERE in_code_tool_id = 'PythonTool')
        UPDATE assistant__user_specific_config SET disabled_tool_ids = ARRAY(
            SELECT id FROM unnest(disabled_tool_ids) WITH ORDINALITY AS disabled(id, ord)
            WHERE id NOT IN (SELECT id FROM retired) ORDER BY ord
        )
        WHERE EXISTS (SELECT 1 FROM retired)
          AND disabled_tool_ids && ARRAY(SELECT id FROM retired)
    """)
    op.execute("DELETE FROM tool WHERE in_code_tool_id = 'PythonTool'")


def downgrade() -> None:
    # The original agent selections cannot be reconstructed.
    op.execute("""
        INSERT INTO tool (name, display_name, description, in_code_tool_id, enabled)
        VALUES ('run_python', 'Code Interpreter',
                'The Code Interpreter Action allows the assistant to execute '
                'Python code in a secure, isolated environment for data analysis, '
                'computation, visualization, and file processing.',
                'PythonTool', true)
    """)
