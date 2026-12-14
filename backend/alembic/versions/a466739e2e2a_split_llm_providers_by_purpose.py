"""split llm providers by purpose

Revision ID: a466739e2e2a
Revises: 6e144432ce76
Create Date: 2026-12-04 11:48:37.410657

Each llm_provider row serves one section of AI Providers, recorded in the new
`llm_provider.purpose` column: CHAT (chat, vision, reasoning and image models),
DECISION (decision models) or VOICE (STT and TTS models).

A row whose models span sections is split. The row keeps its main section:
chat if it has a chat-section model, else decision, else voice. A row with no
model of any section takes its type's section. Each other section gets a new
row of the same type with a copy of the stored credentials (the encrypted
bytes), API base and version, custom config, deployment name, public flag and
group and agent access. Only chat rows stay in auto mode. A new row's name is the
old name with " (Decisions)" or " (Voice)" added. Only voice rows keep
`voice_config`.

Models move with their section:
- A model with flows of one other section only moves to that section's row.
  Everything that points at it (model_role, agents' default model, cost
  overrides, image generation configs, token rate limits, contextual RAG)
  moves with it, because the model id stays.
- A model with flows of two sections (a chat model with DECISION, from the
  decision page) stays on the main row with only the main section's flows.
  A copy on the other section's row carries the other flows. The STT and TTS
  roles move to the copy. The cost override is copied, so each row prices its
  own calls. Agent defaults, image configs, token rate limits and contextual
  RAG serve chat and stay on the original.
- A model with no flow stays on the main row.

The downgrade drops the column and keeps the split rows: the older code reads
each one as an ordinary provider.
"""

from typing import Any

from alembic import op
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from onyx.db.engine.migration_lock_wait import with_bounded_lock_wait


# revision identifiers, used by Alembic.
revision = "a466739e2e2a"
down_revision = "6e144432ce76"
branch_labels = None
depends_on = None

CHAT = "CHAT"
DECISION = "DECISION"
VOICE = "VOICE"

# The flows (llm_model_flow_type, stored by name) each section's models carry.
SECTION_FLOWS: dict[str, frozenset[str]] = {
    CHAT: frozenset({"CHAT", "VISION", "REASONING", "IMAGE_GENERATION"}),
    DECISION: frozenset({"DECISION"}),
    VOICE: frozenset({"STT", "TTS"}),
}
# Main-section precedence for a row whose models span sections.
SECTION_ORDER = (CHAT, DECISION, VOICE)
NAME_SUFFIX = {DECISION: " (Decisions)", VOICE: " (Voice)"}
# The roles that follow a copied model, by the flow they need.
ROLE_FLOWS = {"STT": "STT", "TTS": "TTS"}
DECISION_ONLY_TYPES = frozenset({"typesafe"})
VOICE_ONLY_TYPES = frozenset({"azure_speech", "elevenlabs"})


def _add_column() -> None:
    op.add_column(
        "llm_provider",
        sa.Column(
            "purpose",
            sa.Enum(
                "CHAT",
                "DECISION",
                "VOICE",
                name="llmproviderpurpose",
                native_enum=False,
            ),
            nullable=False,
            server_default="CHAT",
        ),
    )


def _drop_column() -> None:
    op.drop_column("llm_provider", "purpose")


def _sections(flows: set[str]) -> set[str]:
    return {section for section in SECTION_ORDER if flows & SECTION_FLOWS[section]}


def _main_section(provider: Any, sections: set[str]) -> str:
    for section in SECTION_ORDER:
        if section in sections:
            return section
    if provider.provider in DECISION_ONLY_TYPES:
        return DECISION
    if provider.provider in VOICE_ONLY_TYPES:
        return VOICE
    if provider.provider == "zoom_ai":
        return VOICE if provider.has_voice_config else DECISION
    return CHAT


def _model_flows(bind: Connection, provider_id: int) -> dict[int, set[str]]:
    rows = bind.execute(
        sa.text(
            "SELECT mc.id, f.llm_model_flow_type FROM model_configuration AS mc "
            "LEFT JOIN llm_model_flow AS f ON f.model_configuration_id = mc.id "
            "WHERE mc.llm_provider_id = :provider_id ORDER BY mc.id"
        ),
        {"provider_id": provider_id},
    ).all()
    flows: dict[int, set[str]] = {}
    for model_id, flow in rows:
        flows.setdefault(model_id, set()).update({flow} if flow else set())
    return flows


def _create_section_row(bind: Connection, provider_id: int, section: str) -> int:
    new_id = bind.execute(
        sa.text(
            "INSERT INTO llm_provider (name, provider, api_key, api_secret, "
            "api_base, api_version, custom_config, voice_config, deployment_name, "
            "is_public, is_auto_mode, purpose) "
            "SELECT CASE WHEN p.name IS NULL THEN NULL "
            "ELSE p.name || :suffix END, p.provider, p.api_key, p.api_secret, "
            "p.api_base, p.api_version, p.custom_config, "
            "CASE WHEN :keep_voice THEN p.voice_config END, "
            "p.deployment_name, p.is_public, false, :section "
            "FROM llm_provider AS p WHERE p.id = :provider_id RETURNING id"
        ),
        {
            "provider_id": provider_id,
            "section": section,
            # Not :section again: asyncpg needs one type per parameter.
            "keep_voice": section == "VOICE",
            "suffix": NAME_SUFFIX[section],
        },
    ).scalar_one()
    bind.execute(
        sa.text(
            "INSERT INTO llm_provider__user_group (llm_provider_id, user_group_id) "
            "SELECT :new_id, user_group_id FROM llm_provider__user_group "
            "WHERE llm_provider_id = :provider_id ORDER BY user_group_id"
        ),
        {"new_id": new_id, "provider_id": provider_id},
    )
    # Voice runs outside agents, so an agent restriction on a voice row would
    # turn voice off for everyone. Voice rows keep only the group access.
    if section != "VOICE":
        bind.execute(
            sa.text(
                "INSERT INTO llm_provider__persona (llm_provider_id, persona_id) "
                "SELECT :new_id, persona_id FROM llm_provider__persona "
                "WHERE llm_provider_id = :provider_id ORDER BY persona_id"
            ),
            {"new_id": new_id, "provider_id": provider_id},
        )
    return new_id


def _copy_model(
    bind: Connection, model_id: int, new_provider_id: int, section: str
) -> int:
    """A copy of the model on the section's row, with the section's flows."""
    copy_id = bind.execute(
        sa.text(
            "INSERT INTO model_configuration (llm_provider_id, name, is_visible, "
            "display_name, custom_display_name, is_router) "
            "SELECT :new_provider_id, mc.name, "
            "CASE WHEN :section = 'DECISION' THEN false ELSE mc.is_visible END, "
            "mc.display_name, mc.custom_display_name, false "
            "FROM model_configuration AS mc WHERE mc.id = :model_id RETURNING id"
        ),
        {"model_id": model_id, "new_provider_id": new_provider_id, "section": section},
    ).scalar_one()
    section_flows = sorted(SECTION_FLOWS[section])
    bind.execute(
        sa.text(
            "UPDATE llm_model_flow SET model_configuration_id = :copy_id "
            "WHERE model_configuration_id = :model_id "
            "AND llm_model_flow_type IN :flows"
        ).bindparams(sa.bindparam("flows", expanding=True)),
        {"copy_id": copy_id, "model_id": model_id, "flows": section_flows},
    )
    roles = sorted(role for role, flow in ROLE_FLOWS.items() if flow in section_flows)
    if roles:
        bind.execute(
            sa.text(
                "UPDATE model_role SET model_configuration_id = :copy_id "
                "WHERE model_configuration_id = :model_id AND role IN :roles"
            ).bindparams(sa.bindparam("roles", expanding=True)),
            {"copy_id": copy_id, "model_id": model_id, "roles": roles},
        )
    bind.execute(
        sa.text(
            "INSERT INTO model_cost_override (model_configuration_id, "
            "input_cost_per_mtok, output_cost_per_mtok, cache_read_cost_per_mtok) "
            "SELECT :copy_id, input_cost_per_mtok, output_cost_per_mtok, "
            "cache_read_cost_per_mtok FROM model_cost_override "
            "WHERE model_configuration_id = :model_id"
        ),
        {"copy_id": copy_id, "model_id": model_id},
    )
    # Usage on the copy is recorded under its own id, so it gets the same
    # per-model limits as the original.
    bind.execute(
        sa.text(
            "INSERT INTO token_rate_limit (enabled, token_budget, "
            "cost_budget_cents, period, scope, user_group_id, "
            "model_configuration_id, action, threshold_percent, usage_reset_at) "
            "SELECT enabled, token_budget, cost_budget_cents, period, scope, "
            "user_group_id, :copy_id, action, threshold_percent, usage_reset_at "
            "FROM token_rate_limit WHERE model_configuration_id = :model_id "
            "ORDER BY id"
        ),
        {"copy_id": copy_id, "model_id": model_id},
    )
    return copy_id


def _split_provider(bind: Connection, provider: Any) -> None:
    flows_by_model = _model_flows(bind, provider.id)
    sections_by_model = {
        model_id: _sections(flows) for model_id, flows in flows_by_model.items()
    }
    row_sections: set[str] = set().union(*sections_by_model.values())
    main = _main_section(provider, row_sections)
    for section in SECTION_ORDER:
        if section == main or section not in row_sections:
            continue
        new_id = _create_section_row(bind, provider.id, section)
        for model_id, model_sections in sections_by_model.items():
            if section not in model_sections:
                continue
            if model_sections == {section}:
                bind.execute(
                    sa.text(
                        "UPDATE model_configuration SET llm_provider_id = :new_id "
                        "WHERE id = :model_id"
                    ),
                    {"new_id": new_id, "model_id": model_id},
                )
            else:
                _copy_model(bind, model_id, new_id, section)
    # After the section rows: they copy this row's settings, such as
    # voice_config, which the main row then drops when it is not VOICE.
    bind.execute(
        sa.text(
            # One parameter per type: asyncpg rejects :main as both the
            # column's value and a text comparison.
            "UPDATE llm_provider SET purpose = :main, voice_config = "
            "CASE WHEN :keep_voice THEN voice_config END, is_auto_mode = "
            "CASE WHEN :keep_auto_mode THEN is_auto_mode ELSE false END "
            "WHERE id = :id"
        ),
        {
            "main": main,
            "keep_voice": main == "VOICE",
            "keep_auto_mode": main == "CHAT",
            "id": provider.id,
        },
    )
    if main == "VOICE":
        bind.execute(
            sa.text("DELETE FROM llm_provider__persona WHERE llm_provider_id = :id"),
            {"id": provider.id},
        )


def upgrade() -> None:
    bind = op.get_bind()
    with_bounded_lock_wait(bind, _add_column, "Adding llm_provider.purpose")
    providers = bind.execute(
        sa.text(
            "SELECT id, provider, voice_config IS NOT NULL AS has_voice_config "
            "FROM llm_provider ORDER BY id"
        )
    ).all()
    for provider in providers:
        _split_provider(bind, provider)


def downgrade() -> None:
    with_bounded_lock_wait(op.get_bind(), _drop_column, "Dropping llm_provider.purpose")
