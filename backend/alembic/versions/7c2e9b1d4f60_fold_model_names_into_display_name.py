"""fold model names into display_name

Revision ID: 7c2e9b1d4f60
Revises: a466739e2e2a
Create Date: 2026-12-07 14:10:00.000000

A model now has one stored name, `model_configuration.display_name`: the name
it shows, or null to show its `name`. Before this revision the API worked the
name out on every read (the admin's `custom_display_name`, else the stored
`display_name`, else a readable name parsed from the id), so few rows stored
one. This revision stores what each model shows today, so nothing changes on
screen:

- `custom_display_name` when the admin set one;
- else the stored `display_name`;
- else the readable name the API built: a voice model's catalog name, else the
  enrichment map's name for the model, else a name built from the id (with a
  Bedrock cross-region model's region added).

A name equal to the model's `name` is stored as null. `custom_display_name` is
no longer read or written; a later revision drops it.

The readable-name logic is frozen here (the voice names, the enrichment lookup
and the id-to-name builder), so later code changes do not change what this
revision writes. The enrichment map is read from the bundled
`onyx/llm/model_metadata_enrichments.json` at run time. LiteLLM's own model data
is not consulted: no LiteLLM entry carries a display name the enrichment map
lacks for a stored model.
"""

import json
import pathlib
import re

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "7c2e9b1d4f60"
down_revision = "a466739e2e2a"
branch_labels = None
depends_on = None


# The voice catalog's names when this revision was written.
_VOICE_NAMES: dict[tuple[str, str], str] = {
    ("openai", "whisper-1"): "Whisper v1",
    ("openai", "gpt-transcribe"): "GPT Transcribe",
    ("openai", "tts-1"): "TTS-1",
    ("openai", "tts-1-hd"): "TTS-1 HD",
    ("azure_speech", "default"): "Azure Speech Recognition",
    ("azure_speech", "neural"): "Neural TTS",
    ("elevenlabs", "scribe_v2_realtime"): "Scribe v2 Realtime",
    ("elevenlabs", "scribe_v1"): "Scribe v1",
    ("elevenlabs", "eleven_multilingual_v2"): "Multilingual v2",
    ("elevenlabs", "eleven_turbo_v2_5"): "Turbo v2.5",
    ("elevenlabs", "eleven_monolingual_v1"): "Monolingual v1",
    ("zoom_ai", "scribe-live"): "Zoom Scribe Live",
}

_HYPHENATED_MODEL_NAMES = ("gpt-oss",)
_REGION_PREFIXES = ("us.", "eu.", "apac.", "global.", "us-gov.")


def _enrichment_names() -> dict[str, str]:
    path = (
        pathlib.Path(__file__).resolve().parents[2]
        / "onyx"
        / "llm"
        / "model_metadata_enrichments.json"
    )
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return {
        key: value["display_name"]
        for key, value in data.items()
        if isinstance(value, dict) and isinstance(value.get("display_name"), str)
    }


def _name_from_id(model_name: str) -> str:
    """The id-to-name builder as it was when this revision was written."""
    try:
        base_name = model_name.split("/")[-1]
        size_suffix = ""
        if ":" in base_name:
            base_name, tag = base_name.rsplit(":", 1)
            if re.match(r"^\d+[bBmM]$", tag):
                size_suffix = f" {tag.upper()}"
        base_name_lower = base_name.lower()
        for hyphenated in _HYPHENATED_MODEL_NAMES:
            if base_name_lower.startswith(hyphenated):
                return hyphenated.upper() + size_suffix
        cleaned = re.sub(r"[-@]\d{4}-?\d{2}-?\d{2}", "", base_name)
        cleaned = re.sub(r"-exp-\d{2}-\d{2}", "", cleaned)
        cleaned = re.sub(r"-v\d+$", "", cleaned)
        gpt_prefix = ""
        if base_name_lower.startswith("gpt-"):
            gpt_prefix = "GPT-"
            cleaned = cleaned[len(gpt_prefix) :]
        cleaned = cleaned.replace("-", " ").replace("_", " ")
        cleaned = re.sub(r"(\d) (\d)(?!\d)", r"\1.\2", cleaned)
        words = []
        for index, word in enumerate(cleaned.split()):
            if gpt_prefix and index == 0 and re.match(r"^\d", word):
                words.append(word)
            elif word.isdigit() or re.match(r"^\d+\.?\d*$", word):
                words.append(word)
            else:
                words.append(word.title())
        return gpt_prefix + " ".join(words) + size_suffix
    except Exception:
        return model_name


def _readable_name(
    provider: str, model_name: str, voice_only: bool, enrichments: dict[str, str]
) -> str:
    if voice_only and (provider, model_name) in _VOICE_NAMES:
        return _VOICE_NAMES[(provider, model_name)]
    key = (
        model_name
        if model_name.startswith(f"{provider}/")
        else f"{provider}/{model_name}"
    )
    name = enrichments.get(key)
    if name is None and "/" in key:
        name = enrichments.get(key.split("/", 1)[-1])
    if name is None:
        name = _name_from_id(key)
    base = key.split("/")[-1].lower()
    region = next(
        (prefix.rstrip(".") for prefix in _REGION_PREFIXES if base.startswith(prefix)),
        None,
    )
    return f"{name} ({region})" if region else name


def upgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT mc.id, mc.name, mc.display_name, mc.custom_display_name, "
            "lp.provider, "
            "COALESCE(BOOL_AND(f.llm_model_flow_type IN ('STT', 'TTS')), false) "
            "AND COUNT(f.llm_model_flow_type) > 0 AS voice_only "
            "FROM model_configuration mc "
            "JOIN llm_provider lp ON lp.id = mc.llm_provider_id "
            "LEFT JOIN llm_model_flow f ON f.model_configuration_id = mc.id "
            "GROUP BY mc.id, lp.provider"
        )
    ).all()
    enrichments = _enrichment_names()
    updates: list[dict[str, object]] = []
    for model_id, name, display_name, custom_display_name, provider, voice_only in rows:
        chosen = (
            (custom_display_name or "").strip()
            or (display_name or "").strip()
            or _readable_name(provider, name, bool(voice_only), enrichments)
        )
        stored = chosen if chosen != name else None
        if stored != display_name:
            updates.append({"id": model_id, "display_name": stored})
    if updates:
        bind.execute(
            sa.text(
                "UPDATE model_configuration SET display_name = :display_name "
                "WHERE id = :id"
            ),
            updates,
        )


def downgrade() -> None:
    # The stored names stay: the previous code reads `display_name` too, and a
    # rename the admin made after this revision is only there.
    pass
