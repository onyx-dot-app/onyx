"""rename legacy voice model names

Revision ID: c4addd9cad37
Revises: d691cb3d06ce
Create Date: 2026-12-04 11:24:34.701072

The old voice admin UI saved card ids, not model ids, as a voice provider's
STT / TTS model, and d691cb3d06ce copied them verbatim. Each such voice model
row takes the id its voice client actually used:

- azure_speech: azure-speech-stt -> default, azure-speech-tts -> neural.
  Azure ignores the model name; these are the ids its client lists.
- elevenlabs: elevenlabs-stt -> scribe_v1, elevenlabs-tts ->
  eleven_multilingual_v2, the client's fallbacks for an unknown name.
- openai: whisper -> whisper-1.

When the provider already has a row with the new name, the old row merges
into it: its roles move over, the existing row gets the flow, it stays
visible if either row was, and the old row is deleted.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.engine import Connection


# revision identifiers, used by Alembic.
revision = "c4addd9cad37"
down_revision = "d691cb3d06ce"
branch_labels = None
depends_on = None

# (llm_provider.provider, old name, new name, llm_model_flow_type)
RENAMES: tuple[tuple[str, str, str, str], ...] = (
    ("azure_speech", "azure-speech-stt", "default", "STT"),
    ("azure_speech", "azure-speech-tts", "neural", "TTS"),
    ("elevenlabs", "elevenlabs-stt", "scribe_v1", "STT"),
    ("elevenlabs", "elevenlabs-tts", "eleven_multilingual_v2", "TTS"),
    ("openai", "whisper", "whisper-1", "STT"),
)


def _rename(
    bind: Connection, provider_type: str, old_name: str, new_name: str, flow: str
) -> None:
    rows = bind.execute(
        sa.text(
            "SELECT mc.id, mc.llm_provider_id, mc.is_visible "
            "FROM model_configuration AS mc "
            "JOIN llm_provider AS p ON p.id = mc.llm_provider_id "
            "WHERE p.provider = :provider_type AND mc.name = :old_name "
            "AND EXISTS (SELECT 1 FROM llm_model_flow AS f "
            "WHERE f.model_configuration_id = mc.id "
            "AND f.llm_model_flow_type = :flow) "
            "ORDER BY mc.id"
        ),
        {"provider_type": provider_type, "old_name": old_name, "flow": flow},
    ).all()
    for row in rows:
        target = bind.execute(
            sa.text(
                "SELECT id, is_visible FROM model_configuration "
                "WHERE llm_provider_id = :provider_id AND name = :new_name"
            ),
            {"provider_id": row.llm_provider_id, "new_name": new_name},
        ).first()
        if target is None:
            bind.execute(
                sa.text(
                    "UPDATE model_configuration SET name = :new_name WHERE id = :id"
                ),
                {"new_name": new_name, "id": row.id},
            )
            continue
        bind.execute(
            sa.text(
                "INSERT INTO llm_model_flow (llm_model_flow_type, model_configuration_id) "
                "SELECT f.llm_model_flow_type, :target_id FROM llm_model_flow AS f "
                "WHERE f.model_configuration_id = :old_id "
                "ON CONFLICT DO NOTHING"
            ),
            {"target_id": target.id, "old_id": row.id},
        )
        bind.execute(
            sa.text(
                "UPDATE model_role SET model_configuration_id = :target_id "
                "WHERE model_configuration_id = :old_id"
            ),
            {"target_id": target.id, "old_id": row.id},
        )
        # The target keeps its own cost override; otherwise it takes the old
        # row's, which the delete below would cascade away.
        bind.execute(
            sa.text(
                "UPDATE model_cost_override SET model_configuration_id = :target_id "
                "WHERE model_configuration_id = :old_id AND NOT EXISTS ("
                "SELECT 1 FROM model_cost_override AS o "
                "WHERE o.model_configuration_id = :target_id)"
            ),
            {"target_id": target.id, "old_id": row.id},
        )
        # Spending limits move too. An enabled limit that the target already
        # has for the same bucket stays the target's, as the unique index needs.
        bind.execute(
            sa.text(
                "UPDATE token_rate_limit AS l SET model_configuration_id = :target_id "
                "WHERE l.model_configuration_id = :old_id AND NOT (l.enabled AND EXISTS ("
                "SELECT 1 FROM token_rate_limit AS t "
                "WHERE t.enabled AND t.model_configuration_id = :target_id "
                "AND t.scope = l.scope "
                "AND COALESCE(t.user_group_id, 0) = COALESCE(l.user_group_id, 0) "
                "AND t.period = l.period AND t.action = l.action "
                "AND COALESCE(t.threshold_percent, 0) = COALESCE(l.threshold_percent, 0)))"
            ),
            {"target_id": target.id, "old_id": row.id},
        )
        bind.execute(
            sa.text(
                "UPDATE model_configuration SET is_visible = :visible WHERE id = :id"
            ),
            {"visible": bool(row.is_visible or target.is_visible), "id": target.id},
        )
        bind.execute(
            sa.text("DELETE FROM model_configuration WHERE id = :id"),
            {"id": row.id},
        )


def upgrade() -> None:
    bind = op.get_bind()
    for provider_type, old_name, new_name, flow in RENAMES:
        _rename(bind, provider_type, old_name, new_name, flow)


def downgrade() -> None:
    # The old names were never real model ids, and d691cb3d06ce's downgrade
    # removes every voice model anyway, so there is nothing to restore.
    pass
