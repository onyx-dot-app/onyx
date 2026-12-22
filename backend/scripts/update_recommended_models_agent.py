"""Regenerate recommended-models.json with the OpenAI Responses API.

Hands a compact digest of the OpenRouter catalog to an OpenAI Responses API
call with the built-in web_search tool, and lets the model decide what each
vendor recommends today. Model names change with every vendor release, so no
hardcoded family list picks models: update_recommended_models_rules.json only
names each section's vendors and the balanced family its default must come
from.

The agent returns strict JSON (per-provider default + visible models + a
rationale). The script validates every pick against the catalog, rejects
picks older than the models they would replace, and bumps version/updated_at
only on real changes. It never pushes: the workflow opens a reviewed PR and
PR CI (provider chat tests against every recommended model) is the gate.
When the agent output does not validate, the run fails; nothing else writes
the file.

Standard-library-only on purpose (the Responses plumbing lives in the shared
openai_agent.py helper), so any python3 with OPENAI_API_KEY can run it. Set
OPENAI_MODEL (or --model) to change the reasoning model.

Usage:
    python backend/scripts/update_recommended_models_agent.py            # dry-run
    python backend/scripts/update_recommended_models_agent.py --write
    python backend/scripts/update_recommended_models_agent.py --classify-failure LOG
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from openai_agent import (  # ty: ignore[unresolved-import]  # noqa: E402
    call_responses_api,
    extract_output_text,
)

BACKEND_DIR = SCRIPT_DIR.parent
DEFAULT_OUTPUT = (
    BACKEND_DIR / "onyx" / "llm" / "well_known_providers" / "recommended-models.json"
)
DEFAULT_RULES = SCRIPT_DIR / "update_recommended_models_rules.json"

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

IdTransform = Literal["strip_prefix", "strip_prefix_dots_to_dashes", "keep_full_id"]
ID_TRANSFORMS = ("strip_prefix", "strip_prefix_dots_to_dashes", "keep_full_id")


@dataclass
class RecommendedModel:
    name: str
    display_name: str | None = None


@dataclass
class ProviderSection:
    """One provider section, in the on-disk shape of recommended-models.json.

    A local mirror rather than the runtime schema (LLMRecommendations): CI
    validates the generated file against the real schema, and staying
    import-free keeps this script runnable with a bare python3.
    """

    default_model: str
    additional_visible_models: list[RecommendedModel]


@dataclass
class RecommendedModelsFile:
    version: str
    updated_at: str
    providers: dict[str, ProviderSection]


@dataclass
class CatalogModel:
    """One entry of the OpenRouter /api/v1/models catalog (fields we use)."""

    id: str
    name: str
    created: int
    pricing: dict[str, Any]
    architecture: dict[str, Any]
    expiration_date: str | None

    @classmethod
    def from_json(cls, entry: dict[str, Any]) -> "CatalogModel":
        return cls(
            id=entry["id"],
            name=entry["name"],
            created=entry.get("created") or 0,
            pricing=entry.get("pricing") or {},
            architecture=entry.get("architecture") or {},
            expiration_date=entry.get("expiration_date"),
        )

    @property
    def vendor(self) -> str:
        return self.id.split("/", 1)[0]

    @property
    def output_modalities(self) -> list[str]:
        value = self.architecture.get("output_modalities")
        return value if isinstance(value, list) else []

    @property
    def is_free(self) -> bool:
        if self.id.endswith(":free"):
            return True
        return (
            self.pricing.get("prompt") == "0" and self.pricing.get("completion") == "0"
        )

    def is_expired(self, now: date) -> bool:
        if not self.expiration_date:
            return False
        try:
            return date.fromisoformat(self.expiration_date) <= now
        except ValueError:
            return False


@dataclass
class DefaultFamily:
    """The balanced family a section's default_model must come from."""

    label: str
    include_regex: str
    exclude_regex: str | None

    def matches(self, model: CatalogModel) -> bool:
        return re.search(self.include_regex, model.id) is not None and not (
            self.exclude_regex and re.search(self.exclude_regex, model.id)
        )


@dataclass
class SectionRules:
    id_transform: IdTransform
    emit_display_name: bool
    vendors: list[str]
    default_family: DefaultFamily


def load_rules(path: Path) -> dict[str, SectionRules]:
    sections: dict[str, SectionRules] = {}
    for section_name, payload in json.loads(path.read_text())["sections"].items():
        id_transform = payload["id_transform"]
        if id_transform not in ID_TRANSFORMS:
            raise ValueError(
                f"Section '{section_name}' has unknown id_transform {id_transform!r}"
            )
        family = payload["default_family"]
        sections[section_name] = SectionRules(
            id_transform=id_transform,
            emit_display_name=payload["emit_display_name"],
            vendors=payload["vendors"],
            default_family=DefaultFamily(
                label=family["label"],
                include_regex=family["include_regex"],
                exclude_regex=family.get("exclude_regex"),
            ),
        )
    return sections


def load_previous(path: Path) -> RecommendedModelsFile:
    return _parse_file(path.read_text())


def _parse_file(text: str) -> RecommendedModelsFile:
    payload = json.loads(text)
    return RecommendedModelsFile(
        version=payload["version"],
        updated_at=payload["updated_at"],
        providers={
            section_name: ProviderSection(
                default_model=section["default_model"],
                additional_visible_models=[
                    RecommendedModel(
                        name=model["name"], display_name=model.get("display_name")
                    )
                    for model in section.get("additional_visible_models", [])
                ],
            )
            for section_name, section in payload["providers"].items()
        },
    )


def load_published(path: Path) -> RecommendedModelsFile | None:
    """The file as deployments read it from origin/main, or None outside git.

    Runs git from the output file's directory: in CI this script runs from a
    separate tooling checkout.
    """
    try:
        text = subprocess.run(
            ["git", "show", f"origin/main:./{path.name}"],
            cwd=path.resolve().parent,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_file(text)


def fetch_catalog(url: str, timeout: float) -> list[CatalogModel]:
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"Refusing non-HTTP catalog URL: {url!r}")
    request = urllib.request.Request(  # noqa: S310
        url, headers={"Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        payload = json.loads(response.read())
    return _parse_catalog(payload)


def load_catalog_file(path: Path) -> list[CatalogModel]:
    return _parse_catalog(json.loads(path.read_text()))


def _parse_catalog(payload: Any) -> list[CatalogModel]:
    entries = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        raise ValueError("Catalog payload is not a model list")
    return [CatalogModel.from_json(entry) for entry in entries]


def derive_native_name(model: CatalogModel, section: SectionRules) -> str:
    if section.id_transform == "keep_full_id":
        return model.id
    bare = model.id.split("/", 1)[1] if "/" in model.id else model.id
    if section.id_transform == "strip_prefix_dots_to_dashes":
        return bare.replace(".", "-")
    return bare


def section_catalog(
    section: SectionRules, catalog: list[CatalogModel]
) -> list[CatalogModel]:
    return [model for model in catalog if model.vendor in section.vendors]


def visible_models(section: ProviderSection | None) -> list[RecommendedModel]:
    if section is None:
        return []
    by_name: dict[str, RecommendedModel] = {}
    for model in [
        RecommendedModel(name=section.default_model),
        *section.additional_visible_models,
    ]:
        existing = by_name.get(model.name)
        if existing is None or (model.display_name and not existing.display_name):
            by_name[model.name] = model
    return list(by_name.values())


def sections_equal(a: ProviderSection, b: ProviderSection) -> bool:
    # Compare the runtime-visible view (the runtime normalizes to default-first
    # and dedupes), not raw file order.
    def key(section: ProviderSection) -> tuple[Any, ...]:
        return (
            section.default_model,
            tuple(
                (model.name, model.display_name) for model in visible_models(section)
            ),
        )

    return key(a) == key(b)


def bump_version(version: str) -> str:
    parts = version.split(".")
    if not parts[-1].isdigit():
        raise ValueError(f"Cannot bump non-numeric version {version!r}")
    parts[-1] = str(int(parts[-1]) + 1)
    return ".".join(parts)


def serialize(recommendations: RecommendedModelsFile) -> str:
    providers: dict[str, Any] = {}
    for section_name, section in recommendations.providers.items():
        models: list[dict[str, str]] = []
        for model in section.additional_visible_models:
            entry = {"name": model.name}
            if model.display_name:
                entry["display_name"] = model.display_name
            models.append(entry)
        providers[section_name] = {
            "default_model": section.default_model,
            "additional_visible_models": models,
        }
    data = {
        "version": recommendations.version,
        "updated_at": recommendations.updated_at,
        "providers": providers,
    }
    return json.dumps(data, indent=2) + "\n"


DEFAULT_AGENT_MODEL = "gpt-6.2-sol"
# Cap per vendor section so the prompt stays small enough to leave room for
# web search results; catalogs list every variant ever released.
MAX_MODELS_PER_VENDOR = 50


def _output_schema(section_names: list[str]) -> dict[str, Any]:
    """Strict-mode JSON schema. Each section is a fixed property, so the agent
    cannot put one vendor's models under another section's label."""
    section_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "default_model": {"type": "string"},
            "additional_visible_models": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "display_name": {"type": ["string", "null"]},
                    },
                    "required": ["name", "display_name"],
                    "additionalProperties": False,
                },
            },
            "rationale": {"type": "string"},
        },
        "required": ["default_model", "additional_visible_models", "rationale"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "providers": {
                "type": "object",
                "properties": dict.fromkeys(section_names, section_schema),
                "required": section_names,
                "additionalProperties": False,
            },
            "summary": {"type": "string"},
        },
        "required": ["providers", "summary"],
        "additionalProperties": False,
    }


PROMPT_TEMPLATE = """\
You are updating `recommended-models.json` for Onyx, an enterprise AI assistant
platform. Production deployments fetch this file from GitHub and surface exactly
these models to admins configuring providers in "Auto" mode — the default model
plus a short visible list. Your picks ship to every deployment, so recommend
only models you are confident are the vendor's current recommended lineup.

Sections and their naming conventions (native names, NOT OpenRouter ids). A
section lists ONLY its own vendor's models:
- openai: openai/* models only; strip the "openai/" prefix (e.g.
  "gpt-6.1-sol"). No display_name.
- anthropic: anthropic/* models only; strip "anthropic/" and replace "." with
  "-" (e.g. "claude-opus-5").
- vertex_ai: google/* models only; strip the "google/" prefix (e.g.
  "gemini-3.1-pro-preview").
- openrouter: keep the full "vendor/id" OpenRouter id (e.g. "z-ai/glm-5.3").

Selection rules:
- Use web search against each vendor's CURRENT docs, announcements, and model
  pages. Do NOT rely on the catalog alone: vendors keep selling superseded
  models, and a model still being listed does NOT mean it is recommended.
- A model is a good pick only if the vendor currently positions it as part of
  its recommended lineup for a general-purpose enterprise assistant. If the
  vendor replaced a family with a newer line, the old line is NOT a good pick
  even if it is still sold. Model names change with each release (new tier
  names, new generations); follow the vendor's current names, not the names
  in the current file.
- Never go back a generation. Do not add a model that is older than the
  current file's models from the same vendor (for example, never add a
  gpt-5.x model while gpt-6.x models are current). The validator rejects such
  picks.
- default_model is the vendor's balanced general-purpose tier: strong, current,
  and mid-priced (e.g. OpenAI Sol, Anthropic Opus, Gemini Pro/Argon, GLM). It MUST
  match the section's `default_family` regex in the section rules below. Never
  make a premium tier (OpenAI Astra, Anthropic Fable, "-pro" variants, anything
  priced several times the balanced tier) the default: it becomes the default
  for every Auto-mode deployment, so cost matters more than peak capability.
  Premium tiers may still appear in additional_visible_models.
- Cover tiers per vendor where they exist: the default, cheaper/faster
  current-tier options, and optionally one premium tier. Keep each list tight:
  about 3-5 models.
- Skip free tiers (":free" ids / $0 pricing), image/audio/embedding-only
  models, models without text output, and expired models.
- display_name: emit for anthropic, vertex_ai, and openrouter sections only —
  human-friendly name without the vendor prefix (e.g. "Claude Opus 5",
  "Gemini 3.1 Pro"). Use null for the openai section.
- Every name MUST be a native name derivable from the catalog digest below
  (exact string after the section's transform). Do not invent model names.

Output: one object per section under `providers` with default_model,
additional_visible_models (include the default), a one-paragraph rationale
naming what you checked, plus a top-level summary for the PR body.

== CURRENT recommended-models.json ==
{current_file}

== Section rules (each section's vendors and the regex its default must match) ==
{rules_file}

== OpenRouter catalog digest (newest first per vendor) ==
{catalog_digest}
"""

FAILURE_CONTEXT_TEMPLATE = """\
== PREVIOUS ATTEMPT FAILED CI ==
The last generated PR failed the provider chat tests — real API calls against
each recommended model. Timeouts and other transient errors were already
retried before this run. Read the error for each failing model:
- The provider rejected the model (unknown model, not found, deprecated, no
  access): drop or replace that model with a CURRENT model. Never replace it
  with an older generation.
- Onyx failed while handling a model the vendor still recommends (for example
  a 400 VALIDATION_ERROR with "An unexpected error occurred", or a 5xx): that
  is an Onyx bug, not a bad pick. Keep the model; do not swap in an older one.
- Leave every model that did not fail unchanged.

{failure_context}
"""

RETRY_CONTEXT_TEMPLATE = """\
== YOUR PREVIOUS OUTPUT WAS REJECTED ==
Fix these problems and try again:

{errors}
"""

# Error text that means the provider refused the model itself, not a request
# option such as temperature. `(?!=)` skips the "model=" label of the log line,
# and the match stops at a sentence end. Any other failure (timeouts, rate
# limits, 5xx, "could not complete") is transient: the workflow reruns the
# chat tests instead of changing the picks.
_MODEL_REJECTED_RE = re.compile(
    r"model_not_found|unknown model|invalid model|\b404\b|"
    r"\bmodel\b(?!=)(?:(?!\. )[^\n]){0,80}?(not[ _]found|does not exist|deprecated|"
    r"decommissioned|retired|not supported|no access|access denied|"
    r"permission denied|do(es)? not have access)",
    re.IGNORECASE,
)


def classify_failure(log: str) -> Literal["rerun", "repair"]:
    for line in log.splitlines():
        if "provider=" in line and "model=" in line and _MODEL_REJECTED_RE.search(line):
            return "repair"
    return "rerun"


FAILURE_CONTEXT_CHARS = 60_000
FAILURE_JOB_TAIL_LINES = 50
_LOG_LINE_RE = re.compile(r"^(?P<job>[^\t]*)\t[^\t]*\t\S+Z ?(?P<text>.*)$")
_PYTEST_FAILURES_RE = re.compile(r"^=+ FAILURES =+$")
_PYTEST_SECTION_END_RE = re.compile(r"^(-+ Captured |=+ )")


def extract_failure_context(log: str, limit: int = FAILURE_CONTEXT_CHARS) -> str:
    """Keep the header and pytest failure sections of a failed-run log.

    Failed-job logs end with container teardown output, so the tail of the
    log rarely contains the assertion that failed. A failed job with no pytest
    failure section (e.g. a setup error) keeps its last lines. Falls back to
    the tail when the log has no pytest failure section.
    """
    header: list[str] = []
    blocks: list[str] = []
    block: list[str] | None = None
    job_tails: dict[str, deque[str]] = {}
    jobs_with_blocks: set[str] = set()
    for line in log.splitlines():
        match = _LOG_LINE_RE.match(line)
        if match is None:
            if not job_tails:
                header.append(line)
            continue
        job = match.group("job")
        text = match.group("text")
        job_tails.setdefault(job, deque(maxlen=FAILURE_JOB_TAIL_LINES)).append(text)
        if _PYTEST_FAILURES_RE.match(text):
            block = [f"[{job}]"]
            jobs_with_blocks.add(job)
        elif block is not None:
            if _PYTEST_SECTION_END_RE.match(text):
                blocks.append("\n".join(block))
                block = None
            else:
                block.append(text)
    if block is not None:
        blocks.append("\n".join(block))
    if not blocks:
        return log[-limit:]
    unique_blocks = list(dict.fromkeys(blocks))
    other_jobs = [
        "\n".join([f"[{job}] (no pytest failure; last lines)", *tail])
        for job, tail in job_tails.items()
        if job not in jobs_with_blocks
    ]
    return "\n".join([*header, *unique_blocks, *other_jobs])[:limit]


VALID_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9./_-]*$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")


def _created_date(model: CatalogModel) -> str:
    if not model.created:
        return "unknown"
    return datetime.fromtimestamp(model.created, tz=timezone.utc).date().isoformat()


def build_catalog_digest(
    catalog: list[CatalogModel],
    vendors: list[str],
    today: date,
    max_per_vendor: int,
) -> str:
    sections: list[str] = []
    for vendor in vendors:
        models: list[CatalogModel] = sorted(
            (m for m in catalog if m.id.startswith(f"{vendor}/")),
            key=lambda m: (-m.created, m.id),
        )
        lines: list[str] = [
            f"### {vendor} ({len(models)} catalog entries, newest {max_per_vendor} shown)"
        ]
        for model in models[:max_per_vendor]:
            flags: list[str] = []
            if model.is_free:
                flags.append("free")
            if "text" not in model.output_modalities:
                flags.append("no-text-output")
            if model.is_expired(today):
                flags.append("expired")
            elif model.expiration_date:
                flags.append(f"expires {model.expiration_date}")
            # OpenRouter prices are USD per token; report per million tokens.
            # Keep "?" for missing values so an unknown price isn't mistaken
            # for a free tier.
            raw_price: Any = model.pricing.get("prompt")
            if raw_price is None:
                prompt_price = "?"
            else:
                try:
                    prompt_price = f"{float(raw_price) * 1e6:.4g}"
                except (TypeError, ValueError):
                    prompt_price = "?"
            lines.append(
                f"- {model.id} | {model.name} | created {_created_date(model)}"
                f" | prompt ${prompt_price}/Mtok"
                + (f" | FLAGS: {', '.join(flags)}" if flags else "")
            )
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def _alias_to_native(
    section_rules: SectionRules,
    catalog: list[CatalogModel],
) -> tuple[dict[str, str], dict[str, str]]:
    """(alias → canonical native name, foreign alias → its vendor).

    The agent may write a bare catalog id ("claude-fable-5.1") or the full
    OpenRouter id ("anthropic/claude-fable-5.1") where the file wants the
    transformed native name ("claude-fable-5-1"); map all of them so one
    naming glitch doesn't sink an otherwise-correct pick. Names of other
    vendors' models are tracked separately so a Gemini id in the openai
    section is rejected instead of passing as "new/unlisted".
    """
    aliases: dict[str, str] = {}
    foreign: dict[str, str] = {}
    vendors: set[str] = set(section_rules.vendors)
    for model in catalog:
        vendor: str = model.vendor
        native: str = derive_native_name(model, section_rules)
        names: list[str] = [model.id, native]
        if "/" in model.id:
            names.append(model.id.split("/", 1)[1])
        if vendor in vendors:
            aliases.update(dict.fromkeys(names, native))
        else:
            # Keyed loosely: another section's transform may have turned
            # "claude-opus-5.5" into "claude-opus-5-5".
            foreign.update({_loose_key(name): vendor for name in names})
    return aliases, foreign


def _loose_key(name: str) -> str:
    return _NON_ALNUM_RE.sub("", name.lower())


def _resolve_name(
    section_name: str,
    raw_name: str,
    aliases: dict[str, str],
    foreign: dict[str, str],
    previous_names: set[str],
    strict_catalog: bool,
    errors: list[str],
    warnings: list[str],
) -> str | None:
    """Canonicalize one agent-supplied name, or None to reject.

    keep_full_id names ARE OpenRouter ids — they must exist in the catalog.
    Native sections name models in the provider's namespace: an absent
    catalog entry may just mean OpenRouter hasn't listed a real model yet,
    so it warns and PR CI arbitrates. Malformed names and another vendor's
    models are always rejected.
    """
    if not raw_name or not VALID_NAME_RE.match(raw_name):
        errors.append(f"{section_name}: malformed name '{raw_name}'")
        return None
    name = aliases.get(raw_name)
    if name is not None:
        if name != raw_name:
            warnings.append(f"{section_name}: normalized '{raw_name}' -> '{name}'")
        return name
    if raw_name in previous_names:
        return raw_name
    vendor = foreign.get(_loose_key(raw_name))
    if vendor is not None:
        errors.append(
            f"{section_name}: '{raw_name}' is a {vendor} model and does not "
            f"belong in the {section_name} section"
        )
        return None
    if strict_catalog:
        errors.append(f"{section_name}: '{raw_name}' is not an OpenRouter catalog id")
        return None
    warnings.append(
        f"{section_name}: '{raw_name}' is not in the OpenRouter catalog "
        "(may be new/unlisted); PR CI will verify it"
    )
    return raw_name


def _build_provider_section(
    section_name: str,
    pick: dict[str, Any],
    section_rules: SectionRules,
    previous_section: ProviderSection,
    published_section: ProviderSection | None,
    catalog: list[CatalogModel],
    today: date,
    errors: list[str],
    warnings: list[str],
) -> ProviderSection:
    aliases, foreign = _alias_to_native(section_rules, catalog)
    previous_names: set[str] = {m.name for m in visible_models(previous_section)}
    strict_catalog: bool = section_rules.id_transform == "keep_full_id"
    emit_display: bool = section_rules.emit_display_name

    def resolve(raw_name: str) -> str | None:
        return _resolve_name(
            section_name,
            raw_name,
            aliases,
            foreign,
            previous_names,
            strict_catalog,
            errors,
            warnings,
        )

    deduped: list[RecommendedModel] = []
    seen: set[str] = set()
    for entry in pick.get("additional_visible_models") or []:
        name = resolve(entry.get("name") or "")
        if name is None or name in seen:
            continue
        seen.add(name)
        display = entry.get("display_name") if emit_display else None
        deduped.append(RecommendedModel(name=name, display_name=display))

    default_name: str = pick.get("default_model") or ""
    if not default_name:
        errors.append(f"{section_name}: no default_model")
    else:
        resolved_default = resolve(default_name)
        if resolved_default is not None:
            default_name = resolved_default
            if default_name not in seen:
                deduped.insert(0, RecommendedModel(name=default_name))
                seen.add(default_name)

    # default_model first
    deduped.sort(key=lambda m: m.name != default_name)

    catalog_by_native: dict[str, CatalogModel] = {
        derive_native_name(m, section_rules): m
        for m in section_catalog(section_rules, catalog)
    }

    # The default ships to every Auto-mode deployment: premium tiers (Astra,
    # Fable) cost too much, so it must sit in the balanced default family.
    family = section_rules.default_family
    default_entry = catalog_by_native.get(default_name)
    if default_name:
        if default_entry is None:
            errors.append(
                f"{section_name}: default_model '{default_name}' is not in the "
                f"catalog, so it cannot be verified against the default family "
                f"'{family.label}'; pick a listed model"
            )
        elif not family.matches(default_entry):
            errors.append(
                f"{section_name}: default_model '{default_name}' is outside the "
                f"default family '{family.label}' "
                f"({family.include_regex}, excluding {family.exclude_regex}); "
                "premium tiers may only be additional visible models"
            )

    # A repair starts from the failed PR head, so the published models on main
    # also count as current: restoring one is not a downgrade.
    current_names = previous_names | {m.name for m in visible_models(published_section)}
    _reject_older_additions(
        section_name, deduped, current_names, catalog_by_native, errors
    )

    # Soft checks: recommend, don't reject
    for model in deduped:
        entry = catalog_by_native.get(model.name)
        if entry is None:
            continue
        if entry.is_free:
            warnings.append(f"{section_name}: {model.name} is a free tier")
        if "text" not in entry.output_modalities:
            warnings.append(f"{section_name}: {model.name} has no text output")
        if entry.is_expired(today):
            warnings.append(f"{section_name}: {model.name} is expired")

    return ProviderSection(
        default_model=default_name,
        additional_visible_models=deduped,
    )


def _reject_older_additions(
    section_name: str,
    models: list[RecommendedModel],
    previous_names: set[str],
    catalog_by_native: dict[str, CatalogModel],
    errors: list[str],
) -> None:
    """Reject a new model that is older than every current model of its vendor.

    A vendor's older line stays in the catalog after a new generation ships,
    so an otherwise valid name can still take users back a generation (for
    example gpt-5.5 next to gpt-6.x).
    """
    oldest_current: dict[str, CatalogModel] = {}
    for name in previous_names:
        entry = catalog_by_native.get(name)
        if entry is None or not entry.created:
            continue
        oldest = oldest_current.get(entry.vendor)
        if oldest is None or entry.created < oldest.created:
            oldest_current[entry.vendor] = entry

    for model in models:
        if model.name in previous_names:
            continue
        entry = catalog_by_native.get(model.name)
        if entry is None or not entry.created:
            continue
        oldest = oldest_current.get(entry.vendor)
        if oldest is not None and entry.created < oldest.created:
            errors.append(
                f"{section_name}: '{model.name}' (released {_created_date(entry)}) "
                f"is older than every current {entry.vendor} model (oldest: "
                f"'{oldest.id}', released {_created_date(oldest)}); pick a model "
                "from the current generation"
            )


def validate_and_build(
    agent_output: dict[str, Any],
    previous: RecommendedModelsFile,
    published: RecommendedModelsFile,
    catalog: list[CatalogModel],
    rules_path: Path,
    today: date,
) -> tuple[RecommendedModelsFile, dict[str, str], list[str]]:
    """Validate agent picks against the catalog, dedupe, order default-first.

    Returns (new file, {section: rationale}, warnings). Raises on picks that
    are neither in the catalog nor already recommended — a hallucinated model
    would ship to every deployment.
    """
    rules = load_rules(rules_path)
    errors: list[str] = []
    warnings: list[str] = []
    rationales: dict[str, str] = {}
    providers: dict[str, ProviderSection] = {}

    raw_providers = agent_output.get("providers")
    agent_providers: dict[str, dict[str, Any]] = {
        name: entry
        for name, entry in (
            raw_providers.items() if isinstance(raw_providers, dict) else []
        )
        if isinstance(entry, dict)
    }
    missing = set(previous.providers) - set(agent_providers)
    if missing:
        errors.append(f"agent omitted sections: {sorted(missing)}")

    for section_name in previous.providers:
        if section_name not in agent_providers:
            continue
        pick = agent_providers[section_name]
        rationales[section_name] = pick.get("rationale") or ""
        providers[section_name] = _build_provider_section(
            section_name,
            pick,
            rules[section_name],
            previous.providers[section_name],
            published.providers.get(section_name),
            catalog,
            today,
            errors,
            warnings,
        )

    if errors:
        raise ValueError(
            "Invalid agent output:\n" + "\n".join(f"- {e}" for e in errors)
        )

    changed = any(
        not sections_equal(new, previous.providers[name])
        for name, new in providers.items()
    )
    if not changed:
        return previous, rationales, warnings
    return (
        RecommendedModelsFile(
            version=bump_version(previous.version),
            updated_at=f"{today.isoformat()}T00:00:00Z",
            providers=providers,
        ),
        rationales,
        warnings,
    )


def write_rationale(path: Path, summary: str, rationales: dict[str, str]) -> None:
    lines = ["### Why these models (agent rationale)", "", summary, ""]
    for section, rationale in rationales.items():
        if rationale:
            lines.append(f"- **{section}**: {rationale}")
    path.write_text("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write", action="store_true", help="Rewrite the file (default: dry-run)"
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES)
    parser.add_argument(
        "--model",
        default=os.environ.get("OPENAI_MODEL") or DEFAULT_AGENT_MODEL,
        help="OpenAI model for the agent call (env: OPENAI_MODEL)",
    )
    parser.add_argument("--catalog-url", default=None)
    parser.add_argument(
        "--reasoning-effort",
        default=os.environ.get("OPENAI_REASONING_EFFORT") or "medium",
        choices=["none", "low", "medium", "high"],
        help="Reasoning effort for the agent call (env: OPENAI_REASONING_EFFORT)",
    )
    parser.add_argument(
        "--resume",
        default=None,
        metavar="RESPONSE_ID",
        help="Poll an existing background response id instead of submitting",
    )
    parser.add_argument(
        "--catalog-file",
        type=Path,
        default=None,
        help="Read the catalog from a JSON file instead of the API",
    )
    parser.add_argument(
        "--failure-context-file",
        type=Path,
        default=None,
        help="CI failure logs from a previous attempt; the agent fixes its picks",
    )
    parser.add_argument(
        "--rationale-file",
        type=Path,
        default=None,
        help="Write a markdown rationale for the PR body",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=1500.0,
        help="Max seconds to wait on the background response (default 25m)",
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=2,
        help="Agent calls before giving up (the retry gets the validation errors)",
    )
    parser.add_argument(
        "--max-vendor-models",
        type=int,
        default=MAX_MODELS_PER_VENDOR,
        help="Catalog rows per vendor in the prompt digest",
    )
    parser.add_argument(
        "--classify-failure",
        type=Path,
        default=None,
        metavar="LOG",
        help="Print 'repair' if the chat test log shows a provider rejected a "
        "model, else 'rerun', and exit",
    )
    args = parser.parse_args(argv)

    if args.classify_failure:
        print(classify_failure(args.classify_failure.read_text()))
        return 0

    api_key: str | None = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("OPENAI_API_KEY is not set.", file=sys.stderr)
        return 2

    rules = load_rules(args.rules)
    previous: RecommendedModelsFile = load_previous(args.output)
    published: RecommendedModelsFile = load_published(args.output) or previous
    catalog: list[CatalogModel]
    if args.catalog_file:
        catalog = load_catalog_file(args.catalog_file)
    else:
        catalog = fetch_catalog(args.catalog_url or OPENROUTER_MODELS_URL, 30.0)

    today: date = datetime.now(tz=timezone.utc).date()
    vendors: list[str] = sorted(
        {vendor for section in rules.values() for vendor in section.vendors}
    )

    prompt: str = PROMPT_TEMPLATE.format(
        current_file=args.output.read_text(),
        rules_file=args.rules.read_text(),
        catalog_digest=build_catalog_digest(
            catalog, vendors, today, args.max_vendor_models
        ),
    )
    if args.failure_context_file and args.failure_context_file.exists():
        prompt += FAILURE_CONTEXT_TEMPLATE.format(
            failure_context=extract_failure_context(
                args.failure_context_file.read_text()
            )
        )

    schema: dict[str, Any] = _output_schema(list(previous.providers))
    error: str | None = None
    agent_output: dict[str, Any] = {}
    recommendations: RecommendedModelsFile | None = None
    rationales: dict[str, str] = {}
    warnings: list[str] = []

    for attempt in range(args.max_attempts):
        attempt_prompt: str = prompt
        if error:
            attempt_prompt += RETRY_CONTEXT_TEMPLATE.format(errors=error)
        print(f"Calling OpenAI Responses API (model={args.model})...", flush=True)
        response: dict[str, Any] = call_responses_api(
            attempt_prompt,
            args.model,
            api_key,
            schema,
            args.timeout,
            reasoning_effort=args.reasoning_effort,
            response_id=args.resume,
        )
        args.resume = None  # resume applies to the first call only
        try:
            agent_output = json.loads(extract_output_text(response))
            recommendations, rationales, warnings = validate_and_build(
                agent_output, previous, published, catalog, args.rules, today
            )
            error = None
            break
        except (ValueError, json.JSONDecodeError) as e:
            error = str(e)
            print(f"Attempt {attempt + 1} rejected:\n{error}", file=sys.stderr)

    if error or recommendations is None:
        print("Agent output did not validate.", file=sys.stderr)
        return 2

    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    if args.rationale_file:
        write_rationale(
            args.rationale_file,
            agent_output.get("summary") or "",
            rationales,
        )

    serialized: str = serialize(recommendations)
    if serialized == args.output.read_text():
        print(f"{args.output} is up to date.")
        return 0
    if not args.write:
        print(serialized)
        print(f"{args.output} is stale (re-run with --write).", file=sys.stderr)
        return 1
    args.output.write_text(serialized)
    print(f"Updated {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
