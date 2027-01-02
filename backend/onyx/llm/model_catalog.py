"""Typed access to the vendored model catalog in ``price_table/``.

This catalog is the single source of truth for model pricing, limits, and
capability metadata. LiteLLM's ``model_cost`` table is not consulted —
litellm remains only as the provider call/translation layer.

The catalog is refreshed by ``backend/scripts/sync_price_table.py`` (weekly CI
job), which aggregates models.dev (canonical chat pricing), litellm's cost map
(``mode``, per-image/per-second pricing, the 1h cache-write tier, non-chat
models), and OpenRouter (gap-fill pricing for its section).
``model_metadata_enrichments.json`` adds Onyx-owned display fields
(display_name / model_vendor / model_version) on top.
"""

import json
import re
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx

from onyx.llm.constants import LlmProviderNames
from onyx.llm.models import VoiceCatalogModel
from onyx.utils.logger import setup_logger
from onyx.utils.threadpool_concurrency import ThreadSafeDict
from shared_configs.configs import AUTO_LLM_UPDATE_INTERVAL_SECONDS, ONYX_AIRGAPPED

logger = setup_logger()

_CATALOG_DIR = Path(__file__).parent / "price_table"
_SUPPLEMENT_PATH = _CATALOG_DIR / "_supplement.json"
_ENRICHMENTS_PATH = Path(__file__).parent / "model_metadata_enrichments.json"
# Supplement fields that override an entry the upstream feed still lists.
_SUPPLEMENT_OVERRIDE_KEYS = ("supports_decisions", "status")
# The vendor shut the model down. Its entry stays for past usage and for
# providers that still serve it, but no list offers it. "deprecated" is not
# enough: vendors serve a deprecated model until its shutdown date.
_RETIRED_STATUS = "retired"

# Bedrock cross-region inference-profile prefixes (us., eu., global., apac.,
# ...). Matches the sync script's alias derivation.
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

# Providers whose entries should own a bare (unprefixed) model key when several
# provider sections carry the same model id (e.g. "gpt-6-sol" under both "openai"
# and "azure"). Matches the canonical-owner convention litellm's map followed.
_BARE_KEY_PROVIDER_PRIORITY = (
    "openai",
    "anthropic",
    "gemini",
    "vertex_ai",
    "azure",
    "bedrock",
)

_EXTRA_MODEL_ENTRIES: dict[str, dict[str, Any]] = {
    f"{provider}/{model}": {"supports_function_calling": True}
    for provider in ("ollama_chat", "ollama")
    for model in (
        "gpt-oss:120b-cloud",
        "gpt-oss:120b",
        "gpt-oss:20b-cloud",
        "gpt-oss:20b",
        "deepseek-r1:latest",
        "deepseek-r1:1.5b",
        "deepseek-r1:7b",
        "deepseek-r1:8b",
        "deepseek-r1:14b",
        "deepseek-r1:32b",
        "deepseek-r1:70b",
        "deepseek-r1:671b",
        "deepseek-v3.1:latest",
        "deepseek-v3.1:671b",
        "deepseek-v3.1:671b-cloud",
        "gemma3:latest",
        "gemma3:270m",
        "gemma3:1b",
        "gemma3:4b",
        "gemma3:12b",
        "gemma3:27b",
        "qwen3-coder:latest",
        "qwen3-coder:30b",
        "qwen3-coder:480b",
        "qwen3-coder:480b-cloud",
        "qwen3-vl:latest",
        "qwen3-vl:2b",
        "qwen3-vl:4b",
        "qwen3-vl:8b",
        "qwen3-vl:30b",
        "qwen3-vl:32b",
        "qwen3-vl:235b",
        "qwen3-vl:235b-cloud",
        "qwen3-vl:235b-instruct-cloud",
        "kimi-k2:1t",
        "kimi-k2:1t-cloud",
        "glm-4.6:cloud",
        "glm-4.6",
        "glm-4.6-cloud",
    )
}


@lru_cache(maxsize=1)
def _catalog() -> dict[str, dict[str, Any]]:
    """Load every vendored provider file. Returns
    {provider: {"models": {id: entry}, "aliases": {alias: id}}}."""
    catalog: dict[str, dict[str, Any]] = {}
    if not _CATALOG_DIR.is_dir():
        logger.error("Model catalog directory missing: %s", _CATALOG_DIR)
        return catalog

    for path in sorted(_CATALOG_DIR.glob("*.json")):
        if path.name.startswith("_"):
            continue
        try:
            data = json.loads(path.read_text())
            catalog[path.stem] = {
                "models": data.get("models") or {},
                "aliases": data.get("aliases") or {},
            }
        except Exception:
            logger.exception("Failed to load catalog file %s", path)

    # Hand-maintained entries fill upstream gaps (models.dev prunes deprecated
    # generations).
    if _SUPPLEMENT_PATH.exists():
        try:
            supplement = json.loads(_SUPPLEMENT_PATH.read_text())
            for provider, section in supplement.items():
                if provider.startswith("_"):
                    continue
                target = catalog.setdefault(provider, {"models": {}, "aliases": {}})
                for model_id, entry in (section.get("models") or {}).items():
                    if model_id not in target["models"]:
                        if set(entry) <= set(_SUPPLEMENT_OVERRIDE_KEYS):
                            continue
                        target["models"][model_id] = entry
                    else:
                        existing = target["models"][model_id]
                        for key in _SUPPLEMENT_OVERRIDE_KEYS:
                            if key in entry:
                                existing[key] = entry[key]
                    if provider == "bedrock":
                        for region in _BEDROCK_REGION_PREFIXES:
                            target["aliases"].setdefault(
                                f"{region}.{model_id}", model_id
                            )
                target["aliases"].update(
                    {
                        k: v
                        for k, v in (section.get("aliases") or {}).items()
                        if k not in target["aliases"]
                    }
                )
        except Exception:
            logger.exception("Failed to load catalog supplement")
    return catalog


def provider_names() -> list[str]:
    return sorted(_catalog())


def model_supports_decisions(provider: str, model_name: str) -> bool:
    name = model_name.removeprefix(f"{provider}/")
    entry = _vendored_model_entry(provider, name)
    return bool(entry and entry.get("supports_decisions") is True)


VOICE_MODEL_CATALOG: dict[str, tuple[VoiceCatalogModel, ...]] = {
    "openai": (
        VoiceCatalogModel(name="whisper-1", display_name="Whisper v1", direction="stt"),
        VoiceCatalogModel(
            name="gpt-transcribe", display_name="GPT Transcribe", direction="stt"
        ),
        VoiceCatalogModel(name="tts-1", display_name="TTS-1", direction="tts"),
        VoiceCatalogModel(name="tts-1-hd", display_name="TTS-1 HD", direction="tts"),
    ),
    "zoom_ai": (
        VoiceCatalogModel(
            name="scribe-live",
            display_name="Zoom Scribe Live",
            direction="stt",
            recommended=True,
        ),
    ),
    "azure_speech": (
        VoiceCatalogModel(
            name="default",
            display_name="Azure Speech Recognition",
            direction="stt",
            recommended=True,
        ),
        VoiceCatalogModel(
            name="neural", display_name="Neural TTS", direction="tts", recommended=True
        ),
    ),
    "elevenlabs": (
        VoiceCatalogModel(
            name="scribe_v2_realtime",
            display_name="Scribe v2 Realtime",
            direction="stt",
        ),
        VoiceCatalogModel(
            name="scribe_v1",
            display_name="Scribe v1",
            direction="stt",
            recommended=True,
        ),
        VoiceCatalogModel(
            name="eleven_multilingual_v2",
            display_name="Multilingual v2",
            direction="tts",
            recommended=True,
        ),
        VoiceCatalogModel(
            name="eleven_turbo_v2_5", display_name="Turbo v2.5", direction="tts"
        ),
        VoiceCatalogModel(
            name="eleven_monolingual_v1", display_name="Monolingual v1", direction="tts"
        ),
    ),
}


def voice_models_for_provider(provider: str) -> tuple[VoiceCatalogModel, ...]:
    return VOICE_MODEL_CATALOG.get(provider, ())


# Voice providers whose client serves only some directions. Zoom Scribe has
# no text to speech, whatever the model is named.
_VOICE_DIRECTIONS_BY_PROVIDER: dict[str, frozenset[str]] = {
    "zoom_ai": frozenset({"stt"}),
}


def provider_supports_voice_direction(provider: str, direction: str) -> bool:
    """Whether the provider's voice client serves `direction` ("stt"/"tts")."""
    directions = _VOICE_DIRECTIONS_BY_PROVIDER.get(provider)
    return directions is None or direction in directions


def voice_catalog_model(provider: str, model_name: str) -> VoiceCatalogModel | None:
    name = model_name.removeprefix(f"{provider}/")
    for model in voice_models_for_provider(provider):
        if model.name == name:
            return model
    return None


def voice_model_id(provider: str, model_name: str) -> str:
    """The id the voice API takes: the catalog name, without a `provider/`
    prefix. A name not in the catalog is sent as it is."""
    model = voice_catalog_model(provider, model_name)
    return model.name if model is not None else model_name


def model_supports_stt(provider: str, model_name: str) -> bool:
    model = voice_catalog_model(provider, model_name)
    return model is not None and model.direction == "stt"


def model_supports_tts(provider: str, model_name: str) -> bool:
    model = voice_catalog_model(provider, model_name)
    return model is not None and model.direction == "tts"


def model_supports_chat(provider: str, model_name: str) -> bool:
    if voice_catalog_model(provider, model_name) is not None:
        return False
    name = model_name.removeprefix(f"{provider}/")
    entry = _vendored_model_entry(provider, name)
    if entry is not None:
        return _catalog_mode(entry, name) in CHAT_MODES
    if provider in {"typesafe", "nace", "zoom_ai", "azure_speech", "elevenlabs"}:
        return False
    return True


# Modes a catalog entry can serve a chat request under — entries in any
# other mode (embedding/rerank/image/audio/...) must stay out of
# chat-model surfaces.
CHAT_MODES = frozenset({"chat", "responses", "completion"})

# Name heuristic behind resolve_model_mode's fallback — used for catalog
# entries vendored without a mode and for names outside the catalog. Rerank
# ids check first: the embed-class pattern matches them too.
_RERANK_NAME_PATTERN = re.compile(r"rerank", re.IGNORECASE)
_EMBEDDING_NAME_PATTERN = re.compile(
    r"embed|e5-|bge-|gte-|jina|voyage|rerank|colbert|uae-|instructor",
    re.IGNORECASE,
)


def _mode_from_name(model_name: str) -> str:
    tail = model_name.split("/")[-1]
    if _RERANK_NAME_PATTERN.search(tail):
        return "rerank"
    if _EMBEDDING_NAME_PATTERN.search(tail):
        return "embedding"
    return "chat"


def _catalog_mode(entry: dict[str, Any], model_name: str) -> str:
    """Entries vendored from sources without a mode concept (models.dev-only
    providers like vercel_ai_gateway) ship no mode; without one every
    embedding/rerank entry would resolve as a chat model."""
    mode: Any = entry.get("mode")
    return mode or _mode_from_name(model_name)


def iter_models(provider: str, mode: str | None = None) -> list[str]:
    """Real model ids that a provider serves (aliases excluded). Pass ``mode``
    (e.g. "chat") to restrict to that kind; entries without a mode field
    count as chat unless the id looks non-chat."""
    return _served_models(_catalog().get(provider, {}).get("models", {}), mode)


def _served_models(models: dict[str, Any], mode: str | None) -> list[str]:
    return sorted(
        model_id
        for model_id, entry in models.items()
        if entry.get("status") != _RETIRED_STATUS
        and (mode is None or _catalog_mode(entry, model_id) == mode)
    )


_DATED_SNAPSHOT_SUFFIX = re.compile(r"-\d{4}-?\d{2}-?\d{2}$")


@lru_cache(maxsize=1)
def _supplement_only_model_ids() -> dict[str, frozenset[str]]:
    if not _SUPPLEMENT_PATH.exists():
        return {}
    try:
        supplement = json.loads(_SUPPLEMENT_PATH.read_text())
    except Exception:
        logger.exception("Failed to load catalog supplement %s", _SUPPLEMENT_PATH)
        return {}
    supplement_only: dict[str, frozenset[str]] = {}
    for provider, section in supplement.items():
        if provider.startswith("_"):
            continue
        upstream_path = _CATALOG_DIR / f"{provider}.json"
        try:
            upstream = (
                json.loads(upstream_path.read_text()).get("models") or {}
                if upstream_path.exists()
                else {}
            )
        except Exception:
            logger.exception("Failed to load catalog file %s", upstream_path)
            continue
        supplement_only[provider] = frozenset(
            model_id
            for model_id in section.get("models") or {}
            if model_id not in upstream
        )
    return supplement_only


_PRICING_PREFIX = re.compile(
    r"^(?:(?:\d+|max)-x-(?:\d+|max)|hd|standard|low|medium|high)$"
)


def _is_pricing_or_provider_prefixed(provider: str, model_id: str) -> bool:
    prefix, sep, _ = model_id.partition("/")
    return bool(sep) and (prefix == provider or bool(_PRICING_PREFIX.match(prefix)))


def iter_image_generation_models(
    provider: str, recommended_only: bool = True
) -> list[str]:
    """Non-deprecated image generation models under a provider.

    Always skips pricing keys prefixed with a size or quality (e.g.
    ``1024-x-1024/dall-e-2``) and supplement-only entries (upstream pruned
    them as deprecated). Dated snapshots of a deprecated model count as
    deprecated. Recommended models also skip dated snapshots whose undated
    alias is also listed. Azure has none: its models are deployments the admin
    names, which the deployments listing reports."""
    if provider == LlmProviderNames.AZURE:
        return []
    models = _catalog().get(provider, {}).get("models", {})
    supplement_only = _supplement_only_model_ids().get(provider, frozenset())
    candidates = {
        model_id
        for model_id, entry in models.items()
        if not _is_pricing_or_provider_prefixed(provider, model_id)
        and model_id not in supplement_only
        and entry.get("status") != "deprecated"
        and models.get(_DATED_SNAPSHOT_SUFFIX.sub("", model_id), {}).get("status")
        != "deprecated"
        and _catalog_mode(entry, model_id) == "image_generation"
    }
    if not recommended_only:
        return sorted(candidates)
    return sorted(
        model_id
        for model_id in candidates
        if _DATED_SNAPSHOT_SUFFIX.sub("", model_id) == model_id
        or _DATED_SNAPSHOT_SUFFIX.sub("", model_id) not in candidates
    )


def is_recommended_image_model(provider: str, model_name: str) -> bool:
    """Whether a stored image model belongs in the recommended view. A name
    that another provider's catalog lists (e.g. a proxy that serves
    ``gpt-image-2``) follows that provider's recommendation. Unknown names
    fall back to the name-based mode. Azure recommends none: its models are
    deployments the admin names."""
    if provider == LlmProviderNames.AZURE:
        return False
    prefix, _, bare_name = model_name.partition("/")
    if bare_name and prefix in _catalog():
        model_name = bare_name
    if model_name in iter_image_generation_models(provider):
        return True
    if _vendored_model_entry(provider, model_name) is not None:
        return False
    listed_elsewhere = False
    for other in _catalog():
        if _vendored_model_entry(other, model_name) is None:
            continue
        if model_name in iter_image_generation_models(other):
            return True
        listed_elsewhere = True
    return not listed_elsewhere and resolve_model_mode(model_name) == "image_generation"


def image_generation_model_names() -> list[str]:
    """Every model name the mode lookup (resolve_model_mode) classifies as
    image generation, whatever the provider. Azure deployments run these
    models under names the admin picks, so the deployments listing and the
    Azure form classify a deployment's model with this same lookup."""
    return sorted(
        name
        for name in build_model_map()
        if "/" not in name and resolve_model_mode(name) == "image_generation"
    )


def catalog_display_name(provider: str, model_name: str) -> str | None:
    """The catalog's human name for a model, if it has one beyond the id."""
    entry = _vendored_model_entry(provider, model_name)
    name = entry.get("name") if entry else None
    return name if isinstance(name, str) and name != model_name else None


def _vendored_model_entry(provider: str, model_name: str) -> dict[str, Any] | None:
    """A model's vendored catalog entry for the provider (direct or alias)."""
    section = _catalog().get(provider)
    if not section:
        return None
    return _model_in_section(section, model_name)


def _model_in_section(
    section: dict[str, Any], model_name: str
) -> dict[str, Any] | None:
    """A model's raw catalog entry inside one provider's section."""
    entry = section["models"].get(model_name)
    if entry is not None:
        return entry
    target = section["aliases"].get(model_name)
    return section["models"].get(target) if target else None


# Providers whose inference runs on customer-owned hardware — there is no
# per-token API bill, so catalog pricing (and the cross-provider fallback scan,
# which could match identically-named hosted models) must not apply. Admins
# can still assign a rate via ModelCostOverride.
_LOCAL_PROVIDERS = frozenset({"ollama_chat", "lm_studio", "mock"})


# ---------------------------------------------------------------------------
# Remote catalog (preferred)
#
# Lookups prefer the provider's price_table file on main over the vendored
# copy — a deployment's vendored table is frozen at release time and main's
# sync keeps pace with new models and corrected specs. The vendored file is
# the offline floor: unreachable/failed fetches (and ONYX_AIRGAPPED, which
# never fetches) resolve against it, and entries remote lacks still resolve
# vendored. Provider-scoped only — remote never bare-scans, so a file is
# fetched at most once per provider per TTL window.
# ---------------------------------------------------------------------------

_REMOTE_CATALOG_URL = (
    "https://raw.githubusercontent.com/onyx-dot-app/onyx/main/"
    "backend/onyx/llm/price_table"
)
_REMOTE_FETCH_TIMEOUT_SECONDS = 5.0
# provider -> (fetched_at epoch, section or None). None negative-caches
# failures so repeated misses don't refetch every lookup.
_remote_sections: ThreadSafeDict[str, tuple[float, dict[str, Any] | None]] = (
    ThreadSafeDict()
)
# One lock per provider: workers missing the same provider share one
# download per cache window without serializing unrelated providers
# behind each other's timeouts.
_remote_locks: ThreadSafeDict[str, threading.Lock] = ThreadSafeDict()


def _fetch_provider_file(provider: str) -> httpx.Response:
    """One HTTP call for the provider's remote file. Tests patch this seam
    instead of ``httpx.get`` so unrelated httpx users stay untouched."""
    return httpx.get(
        f"{_REMOTE_CATALOG_URL}/{provider}.json",
        timeout=_REMOTE_FETCH_TIMEOUT_SECONDS,
        follow_redirects=True,
    )


def _remote_section(provider: str) -> dict[str, Any] | None:
    """The provider's price_table file from main, TTL + negative cached."""
    if ONYX_AIRGAPPED or provider in _LOCAL_PROVIDERS:
        return None
    now: float = time.time()
    cached: tuple[float, dict[str, Any] | None] | None = _remote_sections.get(provider)
    if cached is not None and now - cached[0] < AUTO_LLM_UPDATE_INTERVAL_SECONDS:
        return cached[1]
    provider_lock: threading.Lock = _remote_locks.setdefault(provider, threading.Lock())
    with provider_lock:
        # Another worker may have fetched while we waited on the lock.
        cached = _remote_sections.get(provider)
        if cached is not None and now - cached[0] < AUTO_LLM_UPDATE_INTERVAL_SECONDS:
            return cached[1]
        section: dict[str, Any] | None = None
        try:
            response: httpx.Response = _fetch_provider_file(provider)
            if response.status_code == 200:
                # Reject malformed payloads instead of caching shapes that
                # would raise inside _model_in_section / _compat_entry.
                data: dict[str, Any] = response.json()
                models: Any = data.get("models")
                if isinstance(data, dict) and isinstance(models, dict):
                    aliases: Any = data.get("aliases")
                    section = {
                        "models": models,
                        "aliases": aliases if isinstance(aliases, dict) else {},
                    }
        except Exception as e:
            logger.warning("Remote catalog fetch failed for %s: %s", provider, e)
        _remote_sections[provider] = (now, section)
        return section


def find_remote_model_obj(
    provider: str, candidates: list[str]
) -> dict[str, Any] | None:
    """Remote entry rendered in the compat model-map shape."""
    section = _remote_section(provider)
    if section is None:
        return None
    for candidate in candidates:
        entry = _model_in_section(section, candidate)
        if entry is None:
            continue
        try:
            return _compat_entry(provider, entry, candidate)
        except Exception as e:
            logger.warning(
                "Malformed remote catalog entry %s/%s: %s", provider, candidate, e
            )
            return None
    return None


_remote_supplement_cache: ThreadSafeDict[str, tuple[float, dict[str, Any] | None]] = (
    ThreadSafeDict()
)
_SUPPLEMENT_FILE = "_supplement"


def _remote_supplement() -> dict[str, Any] | None:
    """``_supplement.json`` from main, TTL + negative cached."""
    now: float = time.time()
    cached = _remote_supplement_cache.get(_SUPPLEMENT_FILE)
    if cached is not None and now - cached[0] < AUTO_LLM_UPDATE_INTERVAL_SECONDS:
        return cached[1]
    supplement: dict[str, Any] | None = None
    try:
        response: httpx.Response = _fetch_provider_file(_SUPPLEMENT_FILE)
        if response.status_code == 200:
            data: Any = response.json()
            if isinstance(data, dict):
                supplement = data
        else:
            logger.warning(
                "Remote catalog supplement fetch returned HTTP %s",
                response.status_code,
            )
    except Exception as e:
        logger.warning("Remote catalog supplement fetch failed: %s", e)
    _remote_supplement_cache[_SUPPLEMENT_FILE] = (now, supplement)
    return supplement


def iter_latest_models(provider: str, mode: str | None = None) -> list[str] | None:
    """Like ``iter_models``, but from the provider's catalog and supplement on
    main, so it includes models released after this deployment. Air-gapped
    deployments use the vendored catalog. None when either remote file can't
    be read."""
    if ONYX_AIRGAPPED:
        return iter_models(provider, mode)
    section = _remote_section(provider)
    if section is None:
        return None
    supplement = _remote_supplement()
    if supplement is None:
        return None
    provider_supplement: Any = supplement.get(provider, {})
    supplement_models: Any = (
        provider_supplement.get("models", {})
        if isinstance(provider_supplement, dict)
        else None
    )
    # A partial list would read as retirements, so reject malformed files.
    if not isinstance(supplement_models, dict) or not all(
        isinstance(model_id, str) and isinstance(entry, dict)
        for source in (section["models"], supplement_models)
        for model_id, entry in source.items()
    ):
        logger.warning("Remote catalog for %s is malformed", provider)
        return None
    models: dict[str, Any] = dict(section["models"])
    for model_id, entry in supplement_models.items():
        if model_id in models:
            if "status" in entry:
                models[model_id] = {**models[model_id], "status": entry["status"]}
        elif not set(entry) <= set(_SUPPLEMENT_OVERRIDE_KEYS):
            models[model_id] = entry
    return _served_models(models, mode)


def reset_remote_cache() -> None:
    """Testing hook: forget fetched sections."""
    _remote_sections.clear()
    _remote_supplement_cache.clear()
    _remote_locks.clear()


def _strip_colon_tag(model_name: str) -> str:
    return ":".join(model_name.split(":")[:-1]) if ":" in model_name else model_name


def find_model_entry(provider: str, model_name: str) -> dict[str, Any] | None:
    """Resolve a catalog entry for (provider, model_name).

    The provider's remote section wins when fetchable (fresher than the
    release-frozen vendored file), then vendored provider-scoped hits and
    aliases — with the same name normalization find_model_obj used (extra
    provider prefix strip, Ollama ``:tag`` strip) — then a bare-name scan
    across vendored providers. Remote is provider-scoped only; a remote
    bare-scan would fetch a file per provider per miss.
    """
    candidates = [model_name]
    if "/" in model_name:
        candidates.append(model_name.split("/", 1)[1])
    candidates.extend(
        _strip_colon_tag(c) for c in list(candidates) if ":" in c.split("/")[-1]
    )

    remote = _remote_section(provider)
    if remote is not None:
        for candidate in candidates:
            entry = _model_in_section(remote, candidate)
            if entry is None:
                continue
            if not isinstance(entry, dict):
                # A malformed remote entry is a remote miss — resolve against
                # the vendored floor rather than return corrupt data to
                # cost/limit lookups.
                logger.warning(
                    "Malformed remote catalog entry %s/%s", provider, candidate
                )
                break
            return entry

    section = _catalog().get(provider)
    if section is not None:
        for candidate in candidates:
            entry = _model_in_section(section, candidate)
            if entry is not None:
                return entry

    for other in provider_names():
        if other == provider:
            continue
        for candidate in candidates:
            entry = _vendored_model_entry(other, candidate)
            if entry is not None:
                return entry
    return None


def find_model_cost(provider: str, model_name: str) -> dict[str, Any] | None:
    """Cost block for a model: {input, output, cache_read?, cache_write?,
    context_over_200k?}. Values are USD per million tokens."""
    if provider in _LOCAL_PROVIDERS:
        return None
    entry = find_model_entry(provider, model_name)
    return entry.get("cost") if entry else None


def _compat_entry(
    provider: str, entry: dict[str, Any], model_name: str
) -> dict[str, Any]:
    """Render a catalog entry in the legacy litellm.model_cost shape consumed
    by model_capabilities and the model name parser."""
    limit = entry.get("limit") or {}
    modalities = entry.get("modalities") or {}
    inputs = modalities.get("input") or []
    display_name = re.sub(r"\s*\(latest\)\s*$", "", entry.get("name") or "")

    mode: str = _catalog_mode(entry, model_name)

    # Meta-models (openrouter/auto and friends) route each request to a
    # pool endpoint smaller than their advertised pool-max limits. Emitting
    # no output limit keeps callers from sending a max_tokens the routed
    # endpoint then rejects.
    unbounded: bool = bool(entry.get("unbounded"))

    # An output limit at or above the context window is a pool-max
    # fabrication — no chat model emits its whole context on top of input.
    # Upstream vendors these anyway (~250 entries), so treat the claim as
    # untrusted and emit no output limit, same as unbounded.
    limit_output: Any = limit.get("output")
    context: Any = limit.get("context")
    if (
        not unbounded
        and mode == "chat"
        and isinstance(limit_output, (int, float))
        and isinstance(context, (int, float))
        and context > 0
        and limit_output >= context
    ):
        limit_output = None

    return {
        "litellm_provider": provider,
        "mode": mode,
        "max_input_tokens": limit.get("input") or limit.get("context"),
        "max_tokens": limit.get("context"),
        "max_output_tokens": None if unbounded else limit_output,
        "unbounded": unbounded or None,
        "supports_vision": "image" in inputs,
        "supports_reasoning": entry.get("reasoning"),
        "supports_none_reasoning_effort": entry.get("supports_none_reasoning_effort"),
        "supports_function_calling": entry.get("tool_call"),
        "supports_response_schema": entry.get("structured_output"),
        "supports_pdf_input": "pdf" in inputs,
        "display_name": display_name or None,
    }


@lru_cache(maxsize=1)
def build_model_map() -> dict[str, dict[str, Any]]:
    """Render the catalog as a litellm.model_cost-shaped dict.

    Keys are ``{provider}/{model_id}`` plus bare ``{model_id}`` (canonical
    owner wins collisions), matching what find_model_obj and the name parser
    resolve against. Aliases get the same two forms. Enrichments and extra
    entries merge on top, as they did into litellm.model_cost.
    """
    catalog = _catalog()
    ordered_providers = [p for p in _BARE_KEY_PROVIDER_PRIORITY if p in catalog]
    ordered_providers += sorted(
        p for p in catalog if p not in _BARE_KEY_PROVIDER_PRIORITY
    )

    model_map: dict[str, dict[str, Any]] = {}
    for provider in ordered_providers:
        section = catalog[provider]
        for model_id, entry in section["models"].items():
            compat = _compat_entry(provider, entry, model_id)
            model_map[f"{provider}/{model_id}"] = compat
            model_map.setdefault(model_id, compat)
        for alias, target in section["aliases"].items():
            entry = section["models"].get(target)
            if entry is None:
                continue
            compat = _compat_entry(provider, entry, alias)
            model_map[f"{provider}/{alias}"] = compat
            model_map.setdefault(alias, compat)

    model_map.update(_EXTRA_MODEL_ENTRIES)

    if _ENRICHMENTS_PATH.exists():
        try:
            enrichments = json.loads(_ENRICHMENTS_PATH.read_text())
            for model_key, metadata in enrichments.items():
                if model_key in model_map:
                    model_map[model_key].update(metadata)
                else:
                    model_map[model_key] = dict(metadata)
        except Exception:
            logger.exception("Failed to load model metadata enrichments")

    return model_map


def resolve_model_mode(model_name: str) -> str:
    """Resolve a model's type ("chat", "embedding", "rerank", "image", ...)
    from its name — the codebase's single name-based resolver. A cataloged
    entry's mode wins; mode-less and uncataloged names fall back to the
    shared id heuristic."""
    entry = build_model_map().get(model_name)
    if entry is not None:
        return _catalog_mode(entry, model_name)
    return _mode_from_name(model_name)


def is_non_chat_model_name(model_name: str) -> bool:
    """Should this name stay out of chat-model listings?"""
    return resolve_model_mode(model_name) not in CHAT_MODES
