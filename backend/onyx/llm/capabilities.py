"""A model's capabilities, resolved in one place.

A model's capabilities are a fact about the model, keyed by its provider
type and true name. They are never copied per provider row: every reader asks
`model_capabilities`, which tries one pathway in order:

1. Static map: the voice catalog, then the vendored model catalog (with its
   supplement), looked up with the catalog's name normalization
   (`find_model_obj`: provider prefixes, `:tag` suffixes, aliases).
2. Stored facts: for a model the static map does not know, the capabilities
   discovery found or an admin entered, stored on the model's row in
   `llm_model_flow`.
3. Dynamic rules: with nothing stored either, the provider type's default
   (`model_supports_chat`: chat, unless the type serves no chat).

`IMAGE_GENERATION` is not a capability: it marks a model linked for image
generation on its row, so it always comes from the row.

`row_model_capabilities` limits a model's capabilities to what its provider
row may hold (`row_flow_types`), so an older decision or voice row keeps
serving only its own section.
"""

from collections.abc import Iterable
from functools import lru_cache

from onyx.db.enums import LLMModelFlowType, LLMProviderPurpose
from onyx.llm.constants import LlmProviderNames
from onyx.llm.model_capabilities import find_model_obj, get_model_map
from onyx.llm.model_catalog import (
    CHAT_MODES,
    VOICE_MODEL_CATALOG,
    iter_models,
    model_supports_chat,
    model_supports_decisions,
    provider_names,
    provider_supports_voice_direction,
    voice_catalog_model,
)

# Speech to text and text to speech. Models with only these never show as
# chat models, and catalog syncs never remove or hide them: they are not in
# the chat catalog.
VOICE_FLOW_TYPES: tuple[LLMModelFlowType, ...] = (
    LLMModelFlowType.STT,
    LLMModelFlowType.TTS,
)

# The capabilities a row's models may carry, by the row's purpose. A row
# serves one section of AI Providers, so no model mixes these sets.
PURPOSE_FLOW_TYPES: dict[LLMProviderPurpose, frozenset[LLMModelFlowType]] = {
    LLMProviderPurpose.CHAT: frozenset(
        {
            LLMModelFlowType.CHAT,
            LLMModelFlowType.VISION,
            LLMModelFlowType.REASONING,
            LLMModelFlowType.IMAGE_GENERATION,
        }
    ),
    LLMProviderPurpose.DECISION: frozenset({LLMModelFlowType.DECISION}),
    LLMProviderPurpose.VOICE: frozenset(VOICE_FLOW_TYPES),
}

# The purposes each provider type can serve. Types not listed serve chat only.
_TYPE_PURPOSES: dict[str, tuple[LLMProviderPurpose, ...]] = {
    LlmProviderNames.TYPESAFE.value: (LLMProviderPurpose.DECISION,),
    LlmProviderNames.NACE.value: (LLMProviderPurpose.DECISION,),
    LlmProviderNames.ZOOM_AI.value: (
        LLMProviderPurpose.DECISION,
        LLMProviderPurpose.VOICE,
    ),
    LlmProviderNames.AZURE_SPEECH.value: (LLMProviderPurpose.VOICE,),
    LlmProviderNames.ELEVENLABS.value: (LLMProviderPurpose.VOICE,),
    LlmProviderNames.OPENAI.value: (
        LLMProviderPurpose.CHAT,
        LLMProviderPurpose.DECISION,
        LLMProviderPurpose.VOICE,
    ),
    LlmProviderNames.OPENROUTER.value: (
        LLMProviderPurpose.CHAT,
        LLMProviderPurpose.DECISION,
    ),
    LlmProviderNames.VERCEL_AI_GATEWAY.value: (
        LLMProviderPurpose.CHAT,
        LLMProviderPurpose.DECISION,
    ),
}


def provider_purposes(provider_type: str) -> tuple[LLMProviderPurpose, ...]:
    """The sections a provider type can serve, chat first when it can."""
    return _TYPE_PURPOSES.get(provider_type, (LLMProviderPurpose.CHAT,))


# The purpose of a type's one provider row that holds all of its models:
# chat where the type chats, else voice (a decision row saves only through
# upsert_decision_provider, which keeps only decision models).
_MERGED_HOME_PURPOSE: dict[str, LLMProviderPurpose] = {
    LlmProviderNames.OPENAI.value: LLMProviderPurpose.CHAT,
    LlmProviderNames.OPENROUTER.value: LLMProviderPurpose.CHAT,
    LlmProviderNames.VERCEL_AI_GATEWAY.value: LLMProviderPurpose.CHAT,
    LlmProviderNames.ZOOM_AI.value: LLMProviderPurpose.VOICE,
}


def row_flow_types(
    provider_type: str, purpose: LLMProviderPurpose
) -> frozenset[LLMModelFlowType]:
    """The capabilities a row's models may carry. A type's merged home row
    holds every capability the type offers, so one provider serves its chat,
    decision and voice models. Other rows (one row per section, as saved
    before) keep their own section's."""
    if _MERGED_HOME_PURPOSE.get(provider_type) != purpose:
        return PURPOSE_FLOW_TYPES[purpose]
    return frozenset().union(
        *(PURPOSE_FLOW_TYPES[option] for option in provider_purposes(provider_type))
    )


# What a model can do. IMAGE_GENERATION is a per-row link, not a capability.
CAPABILITY_FLOW_TYPES: frozenset[LLMModelFlowType] = frozenset(
    {
        LLMModelFlowType.CHAT,
        LLMModelFlowType.VISION,
        LLMModelFlowType.REASONING,
        LLMModelFlowType.DECISION,
        LLMModelFlowType.STT,
        LLMModelFlowType.TTS,
    }
)


def static_capabilities(
    provider_type: str, model_name: str
) -> frozenset[LLMModelFlowType] | None:
    """Step 1: the static map's capabilities, or None when it does not know
    the model."""
    voice_model = voice_catalog_model(provider_type, model_name)
    if voice_model is not None:
        return frozenset(
            {
                LLMModelFlowType.STT
                if voice_model.direction == "stt"
                else LLMModelFlowType.TTS
            }
        )
    entry = find_model_obj(get_model_map(), provider_type, model_name)
    # An entry with no mode is not a catalog record: the hand-added Ollama
    # entries and enrichment-only keys carry a few fields, so the model's
    # stored capabilities stay the source.
    if entry is None or "mode" not in entry:
        return None
    # Evaluation/decisions models are decision models the catalog seldom flags,
    # so their stored DECISION stays the source.
    if entry.get("mode") in (
        "evaluation",
        "decisions",
    ) and not model_supports_decisions(provider_type, model_name):
        return None
    flows: set[LLMModelFlowType] = set()
    mode = entry.get("mode") or "chat"
    # A catalog audio model on a type with a voice client serves its direction.
    for audio_mode, flow, direction in (
        ("audio_transcription", LLMModelFlowType.STT, "stt"),
        ("audio_speech", LLMModelFlowType.TTS, "tts"),
    ):
        if (
            mode == audio_mode
            and provider_type in VOICE_MODEL_CATALOG
            and provider_supports_voice_direction(provider_type, direction)
        ):
            flows.add(flow)
    if mode in CHAT_MODES:
        flows.add(LLMModelFlowType.CHAT)
        if entry.get("supports_vision"):
            flows.add(LLMModelFlowType.VISION)
        if entry.get("supports_reasoning"):
            flows.add(LLMModelFlowType.REASONING)
    # Match decision support on the same identity the record was found by:
    # the name, or the name without a leading prefix.
    if model_supports_decisions(provider_type, model_name) or (
        "/" in model_name
        and model_supports_decisions(provider_type, model_name.split("/", 1)[1])
    ):
        flows.add(LLMModelFlowType.DECISION)
    return frozenset(flows)


def model_capabilities(
    provider_type: str,
    model_name: str,
    stored: Iterable[LLMModelFlowType] = (),
    type_default: bool = True,
) -> frozenset[LLMModelFlowType]:
    """What the model can do, plus its row's image-generation link. `stored`
    is the model's row flows: consulted only when the static map does not
    know the model, and for the image-generation link. Without
    `type_default`, a model the map does not know and that stores no
    capability has none: a saved row's empty set is a fact, not a gap."""
    stored_flows = frozenset(stored)
    link = stored_flows & {LLMModelFlowType.IMAGE_GENERATION}
    static = static_capabilities(provider_type, model_name)
    if static is not None:
        return static | link
    stored_capabilities = stored_flows & CAPABILITY_FLOW_TYPES
    if stored_capabilities or not type_default:
        return stored_capabilities | link
    default: set[LLMModelFlowType] = set()
    if model_supports_chat(provider_type, model_name):
        default.add(LLMModelFlowType.CHAT)
    return frozenset(default) | link


def row_model_capabilities(
    provider_type: str,
    purpose: LLMProviderPurpose,
    model_name: str,
    stored: Iterable[LLMModelFlowType] = (),
    type_default: bool = True,
) -> frozenset[LLMModelFlowType]:
    """`model_capabilities`, limited to what the model's row may hold."""
    return model_capabilities(
        provider_type, model_name, stored, type_default=type_default
    ) & row_flow_types(provider_type, purpose)


# Capabilities the static map holds for few, named models. SQL filters match
# them by name (`catalog_names_with`), so a saved row whose stored flows
# predate the catalog still matches. Chat, vision and reasoning are stored
# for every catalog model when it is saved, so their SQL filters read the
# stored flows.
NAMED_CAPABILITY_FLOW_TYPES: frozenset[LLMModelFlowType] = frozenset(
    {LLMModelFlowType.DECISION, LLMModelFlowType.STT, LLMModelFlowType.TTS}
)


def catalog_names_with(
    flow: LLMModelFlowType,
) -> dict[str, frozenset[str]]:
    """Per provider type, the catalog model names whose static capabilities
    include `flow` (one of NAMED_CAPABILITY_FLOW_TYPES)."""
    return _catalog_names_with(flow)


@lru_cache(maxsize=None)
def _catalog_names_with(flow: LLMModelFlowType) -> dict[str, frozenset[str]]:
    names: dict[str, set[str]] = {}
    if flow == LLMModelFlowType.DECISION:
        for provider_type in provider_names():
            for model_name in iter_models(provider_type):
                if model_supports_decisions(provider_type, model_name):
                    names.setdefault(provider_type, set()).add(model_name)
    voice_direction = {LLMModelFlowType.STT: "stt", LLMModelFlowType.TTS: "tts"}.get(
        flow
    )
    audio_mode = {
        LLMModelFlowType.STT: "audio_transcription",
        LLMModelFlowType.TTS: "audio_speech",
    }.get(flow)
    for provider_type, models in VOICE_MODEL_CATALOG.items():
        if voice_direction is None or audio_mode is None:
            break
        found = names.setdefault(provider_type, set())
        found.update(
            model.name for model in models if model.direction == voice_direction
        )
        # Catalog audio models resolve to voice too (see `static_capabilities`).
        if provider_supports_voice_direction(provider_type, voice_direction):
            found.update(iter_models(provider_type, mode=audio_mode))
    # A saved name may carry its provider prefix, which the resolver ignores.
    return {
        provider_type: frozenset(
            {*found, *(f"{provider_type}/{name}" for name in found)}
        )
        for provider_type, found in names.items()
        if found
    }
