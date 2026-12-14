"""grant create:integrations and create:plugins to the Basic group

Revision ID: dc7260857abe
Revises: a7c4e2f9b1d3

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "dc7260857abe"
down_revision = "a7c4e2f9b1d3"
branch_labels = None
depends_on = None

BASIC = "(SELECT id FROM user_group WHERE name = 'Basic' AND is_default)"
MEMBERS = f"(SELECT user_id FROM user__user_group WHERE user_group_id = {BASIC})"
TOKENS = "ARRAY['create:integrations', 'create:plugins']"


def upgrade() -> None:
    op.execute(
        "INSERT INTO permission_grant (group_id, permission, grant_source, is_deleted) "
        f"SELECT {BASIC}, unnest({TOKENS}), 'SYSTEM', false "
        "ON CONFLICT (group_id, permission) DO UPDATE SET is_deleted = false"
    )
    op.execute(
        f'UPDATE "user" SET effective_permissions = (effective_permissions - {TOKENS}) '
        f"|| to_jsonb({TOKENS}) WHERE id IN {MEMBERS}"
    )


def downgrade() -> None:
    # An admin can grant the tokens to any group, so each grant goes.
    op.execute(f"DELETE FROM permission_grant WHERE permission = ANY({TOKENS})")
    op.execute(
        f'UPDATE "user" SET effective_permissions = effective_permissions - {TOKENS} '
        f"WHERE effective_permissions ?| {TOKENS}"
    )
