"""fold model names into display_name

Revision ID: 7c2e9b1d4f60
Revises: b7d4e9a1c2f3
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
  model map's name for the model (the enrichment map's, else the bundled model
  catalog's), else a name built from the id (with a Bedrock cross-region
  model's region added).

A name equal to the model's `name` is stored as null. `custom_display_name`
stays only for older Terraform providers; a later revision drops it.

The readable-name logic is frozen here (the voice names, the enrichment lookup
and the id-to-name builder), so later code changes do not change what this
revision writes. The enrichment map and the model catalog are read from the
bundled `onyx/llm/model_metadata_enrichments.json` and `onyx/llm/price_table/`
at run time, as the model map built them.
"""

import json
import pathlib
import re

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "7c2e9b1d4f60"
down_revision = "b7d4e9a1c2f3"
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


_LLM_DIR = pathlib.Path(__file__).resolve().parents[2] / "onyx" / "llm"

# The model map's bare keys go to the first of these providers to list them.
_BARE_KEY_PROVIDER_PRIORITY = (
    "openai",
    "anthropic",
    "gemini",
    "vertex_ai",
    "azure",
    "bedrock",
)


# Bedrock's cross-region prefixes, under which the catalog aliased each
# supplement model.
_BEDROCK_REGION_PREFIXES = (
    "us",
    "eu",
    "global",
    "apac",
    "ap",
    "ca",
    "au",
    "jp",
    "sa",
    "af",
    "me",
)


# The Ollama models the model map added by hand when this revision was written.
_OLLAMA_EXTRA_MODELS = (
    "deepseek-r1:1.5b",
    "deepseek-r1:14b",
    "deepseek-r1:32b",
    "deepseek-r1:671b",
    "deepseek-r1:70b",
    "deepseek-r1:7b",
    "deepseek-r1:8b",
    "deepseek-r1:latest",
    "deepseek-v3.1:671b",
    "deepseek-v3.1:671b-cloud",
    "deepseek-v3.1:latest",
    "gemma3:12b",
    "gemma3:1b",
    "gemma3:270m",
    "gemma3:27b",
    "gemma3:4b",
    "gemma3:latest",
    "glm-4.6",
    "glm-4.6-cloud",
    "glm-4.6:cloud",
    "gpt-oss:120b",
    "gpt-oss:120b-cloud",
    "gpt-oss:20b",
    "gpt-oss:20b-cloud",
    "kimi-k2:1t",
    "kimi-k2:1t-cloud",
    "qwen3-coder:30b",
    "qwen3-coder:480b",
    "qwen3-coder:480b-cloud",
    "qwen3-coder:latest",
    "qwen3-vl:235b",
    "qwen3-vl:235b-cloud",
    "qwen3-vl:235b-instruct-cloud",
    "qwen3-vl:2b",
    "qwen3-vl:30b",
    "qwen3-vl:32b",
    "qwen3-vl:4b",
    "qwen3-vl:8b",
    "qwen3-vl:latest",
)


def _read_json(path: pathlib.Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _model_map_names() -> dict[str, str | None]:
    """The model map's display names, keyed as the map keyed them:
    `{provider}/{id}` and the bare id, for each catalog model and alias, with
    the enrichment map's names on top. A key with no name maps to None, since
    the old parser then built a name from the id.

    The map shared one entry between a provider key and its bare key, so an
    enrichment on either key renamed both; the shared cells below keep that."""
    sections: dict[str, dict[str, dict]] = {}
    for path in sorted((_LLM_DIR / "price_table").glob("*.json")):
        if path.name.startswith("_"):
            continue
        data = _read_json(path)
        sections[path.stem] = {
            "models": data.get("models") or {},
            "aliases": data.get("aliases") or {},
        }
    for provider, section in _read_json(
        _LLM_DIR / "price_table" / "_supplement.json"
    ).items():
        if provider.startswith("_") or not isinstance(section, dict):
            continue
        target = sections.setdefault(provider, {"models": {}, "aliases": {}})
        for model_id, entry in (section.get("models") or {}).items():
            if model_id not in target["models"]:
                # Entries that only flag a model add no model.
                if set(entry) <= {"supports_decisions", "status"}:
                    continue
                target["models"][model_id] = entry
            if provider == "bedrock":
                for region in _BEDROCK_REGION_PREFIXES:
                    target["aliases"].setdefault(f"{region}.{model_id}", model_id)

    def cell_of(entry: dict) -> dict[str, str | None]:
        name = re.sub(r"\s*\(latest\)\s*$", "", entry.get("name") or "")
        return {"name": name or None}

    ordered = [p for p in _BARE_KEY_PROVIDER_PRIORITY if p in sections]
    ordered += sorted(p for p in sections if p not in _BARE_KEY_PROVIDER_PRIORITY)
    cells: dict[str, dict[str, str | None]] = {}
    for provider in ordered:
        section = sections[provider]
        for model_id, entry in section["models"].items():
            cell = cell_of(entry)
            cells[f"{provider}/{model_id}"] = cell
            cells.setdefault(model_id, cell)
        for alias, target_id in section["aliases"].items():
            entry = section["models"].get(target_id)
            if entry is None:
                continue
            cell = cell_of(entry)
            cells[f"{provider}/{alias}"] = cell
            cells.setdefault(alias, cell)

    # The map's hand-added Ollama entries replaced the catalog's and carried
    # no name.
    for provider in ("ollama", "ollama_chat"):
        for model_id in _OLLAMA_EXTRA_MODELS:
            cells[f"{provider}/{model_id}"] = {"name": None}

    for key, value in _read_json(_LLM_DIR / "model_metadata_enrichments.json").items():
        if not isinstance(value, dict):
            continue
        enriched = value.get("display_name")
        cell = cells.setdefault(key, {"name": None})
        if isinstance(enriched, str):
            cell["name"] = enriched
    return {key: cell["name"] for key, cell in cells.items()}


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
    provider: str,
    model_name: str,
    voice_only: bool,
    map_names: dict[str, str | None],
) -> str:
    # The voice catalog lookup ignored a provider prefix on the saved name.
    voice_key = (provider, model_name.removeprefix(f"{provider}/"))
    if voice_only:
        # A voice model showed its catalog name, else its own name; no name
        # was ever built for it.
        return _VOICE_NAMES.get(voice_key, model_name)
    key = (
        model_name
        if model_name.startswith(f"{provider}/")
        else f"{provider}/{model_name}"
    )
    # The exact key wins even with no name; only a missing key falls back to
    # the bare one, as the old parser's lookup did.
    if key in map_names:
        name = map_names[key]
    else:
        name = map_names.get(key.split("/", 1)[-1]) if "/" in key else None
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
    map_names = _model_map_names()
    updates: list[dict[str, object]] = []
    for model_id, name, display_name, custom_display_name, provider, voice_only in rows:
        chosen = (
            (custom_display_name or "").strip()
            or (display_name or "").strip()
            or _readable_name(provider, name, bool(voice_only), map_names)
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
