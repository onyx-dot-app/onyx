"""The name of each skill a user runs, and its sandbox folder.

The model, the skill tools, `/` mentions and the chat skill list all use the
same name:

- A built-in skill is in the reserved namespace ``onyx``: ``onyx:pptx``.
- A skill of a plugin (``skills/<folder>/SKILL.md``) is ``plugin:skill``, also
  when the plugin has one skill.
- A standalone skill (SKILL.md at the bundle root) has its bare name.

When two runnable plugins have the same plugin name, or two standalone skills
have the same name, each of them gets its source as a prefix:
``marketplace:plugin:skill``, ``uploads:skill`` for the user's own uploads, or
``alice:skill`` for an upload that alice@acme.com shares with the user. No
source prefix is ``onyx`` or ``uploads`` unless it means that source. When two
skills still have the same name, the first one in a fixed order keeps it
(company marketplaces before personal ones, then the oldest plugin, then the
skill path). Each other one loads with a suffix of 6 hex characters from its
plugin id and path, for example ``review-kit:deploy-3f9a1c``.

The chat VM folder of a skill is its name with ``:`` replaced by ``--``. A
name segment never holds ``--``, so each folder is one path segment and each
name has its own folder.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Annotated, Final

from pydantic import AfterValidator, Field

from onyx.db.enums import MarketplaceKind
from onyx.skills.models import (
    SKILL_NAME_MAX_LENGTH,
    SKILL_NAME_PATTERN,
    CustomSkillNames,
    PluginSkillKey,
    SkillAddress,
)

if TYPE_CHECKING:
    from onyx.db.plugin_access import UserPluginState

ONYX_NAMESPACE: Final = "onyx"
RESERVED_NAME_DETAIL: Final = (
    f"The name '{ONYX_NAMESPACE}' is reserved for the Onyx built-in skills."
)
UPLOADS_SOURCE: Final = "uploads"
_MARKETPLACE_SUFFIX: Final = "marketplace"
_USER_SUFFIX: Final = "user"
DELEGATED_AGENT_PREFIX: Final = "agent:"
# The address of an agent that the user named with `@`.
MENTIONED_AGENT_PREFIX: Final = "mention:"
_RESERVED_SOURCES: Final = frozenset({ONYX_NAMESPACE, UPLOADS_SOURCE})
_SEPARATOR: Final = ":"
_FOLDER_SEPARATOR: Final = "--"
_SEGMENT: Final = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_MAX_SEGMENTS: Final = 3
# Hex characters in the suffix of a skill whose name another skill keeps.
_SUFFIX_LENGTH: Final = 6
SKILL_ADDRESS_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(
    rf"^{_SEGMENT}(?:{_SEPARATOR}{_SEGMENT}){{0,{_MAX_SEGMENTS - 1}}}$"
)
SKILL_ADDRESS_NAME_MAX_LENGTH: Final = _MAX_SEGMENTS * SKILL_NAME_MAX_LENGTH + (
    _MAX_SEGMENTS - 1
) * len(_SEPARATOR)


def _check_segment_lengths(name: str) -> str:
    if any(len(segment) > SKILL_NAME_MAX_LENGTH for segment in name.split(_SEPARATOR)):
        raise ValueError(
            f"each part of a skill name is at most {SKILL_NAME_MAX_LENGTH} characters"
        )
    return name


SkillAddressName = Annotated[
    str,
    Field(pattern=SKILL_ADDRESS_NAME_PATTERN, max_length=SKILL_ADDRESS_NAME_MAX_LENGTH),
    AfterValidator(_check_segment_lengths),
]
_NOT_SEGMENT_CHARS: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")


def name_error(name: str, label: str) -> str | None:
    """Why ``name`` cannot name a plugin or a standalone skill, or None.
    ``label`` names it in the message, such as ``plugin name 'x'``."""
    if len(name) > SKILL_NAME_MAX_LENGTH or not SKILL_NAME_PATTERN.fullmatch(name):
        return (
            f"The {label} must use only lowercase letters, numbers and single "
            f"hyphens, and at most {SKILL_NAME_MAX_LENGTH} characters."
        )
    if name == ONYX_NAMESPACE:
        return RESERVED_NAME_DETAIL
    return None


def name_segment(text: str, suffix: str) -> str:
    """``text`` as one source prefix segment: lowercase letters, digits and
    single hyphens, at most 64 characters. A reserved prefix gets ``-suffix``
    and an empty one is ``suffix``."""
    segment = _NOT_SEGMENT_CHARS.sub("-", text.lower()).strip("-")
    segment = segment[:SKILL_NAME_MAX_LENGTH].rstrip("-") or suffix
    return f"{segment}-{suffix}" if segment in _RESERVED_SOURCES else segment


def skill_folder(name: str) -> str:
    return name.replace(_SEPARATOR, _FOLDER_SEPARATOR)


def skill_name_path(name: str) -> str:
    """The name as a ``/``-separated path, such as ``acme/plan`` for
    ``acme:plan``. Each segment is a valid Agent Skills name."""
    return name.replace(_SEPARATOR, "/")


def skill_name_from_path(path: str) -> str:
    return path.replace("/", _SEPARATOR)


def _address(segments: Iterable[str], source: str | None = None) -> SkillAddress:
    name = _SEPARATOR.join(segments)
    return SkillAddress(name=name, folder=skill_folder(name), source=source)


def built_in_skill_address(
    built_in_name: str, skill_path: str, skill_name: str
) -> SkillAddress:
    """``onyx:<built-in>``, or ``onyx:<built-in>:<skill>`` for a skill of a
    built-in plugin."""
    if not skill_path:
        return _address((ONYX_NAMESPACE, built_in_name))
    return _address((ONYX_NAMESPACE, built_in_name, skill_name))


def built_in_agent_address(built_in_name: str, agent_name: str) -> str:
    """``onyx:<built-in>:<agent>``, the name of an agent definition that a
    built-in ships."""
    return _SEPARATOR.join((ONYX_NAMESPACE, built_in_name, agent_name))


def _prefixed_id(address: str | None, prefix: str) -> int | None:
    suffix = (address or "").removeprefix(prefix)
    return int(suffix) if suffix != address and suffix.isdigit() else None


def delegated_persona_id(address: str | None) -> int | None:
    """The agent id of ``agent:<id>``, the address of an agent that Onyx can
    call as a subagent; None for another address."""
    return _prefixed_id(address, DELEGATED_AGENT_PREFIX)


def mentioned_persona_id(address: str | None) -> int | None:
    """The agent id of ``mention:<id>``, the address of an agent that the
    user named with `@`; None for another address."""
    return _prefixed_id(address, MENTIONED_AGENT_PREFIX)


def called_persona_id(address: str | None) -> int | None:
    """The agent that a child of `address` runs: an agent that Onyx called
    (``agent:<id>``) or that the user named (``mention:<id>``)."""
    delegated = delegated_persona_id(address)
    # Onyx's own ID is 0, so a test for None.
    return delegated if delegated is not None else mentioned_persona_id(address)


def _source(state: UserPluginState) -> tuple[str, str]:
    """The source prefix of a plugin's skills and the label that names it.
    An upload shared from another user's uploads has the sharer's handle,
    the local part of their email."""
    if state.marketplace_kind != MarketplaceKind.USER_UPLOADS:
        return (
            name_segment(state.marketplace_name, _MARKETPLACE_SUFFIX),
            state.marketplace_name,
        )
    if state.is_author or state.marketplace_owner_email is None:
        return UPLOADS_SOURCE, state.marketplace_name
    sharer = state.marketplace_owner_email
    return name_segment(sharer.split("@", 1)[0], _USER_SUFFIX), sharer


def unique_names(planned: Sequence[tuple[str, str]]) -> list[str]:
    """A unique name for each ``(name, seed)``, in order. The first holder of
    a name keeps it when its last segment fits a skill name. Each other one
    gets a stable hex suffix from its seed on its last segment, cut to fit
    and longer when that name is also taken. Suffixes are chosen after every
    kept name is known, so one never takes a name that a later holder keeps
    and adding a name never changes a name that was free."""
    taken: set[str] = set()
    kept: dict[int, str] = {}
    for index, (name, _) in enumerate(planned):
        last = name.rsplit(_SEPARATOR, 1)[-1]
        if name not in taken and len(last) <= SKILL_NAME_MAX_LENGTH:
            taken.add(name)
            kept[index] = name
    for index, (name, seed) in enumerate(planned):
        if index in kept:
            continue
        head, separator, last = name.rpartition(_SEPARATOR)
        digest = hashlib.sha256(seed.encode()).hexdigest()
        kept[index] = next(
            candidate
            for length in range(_SUFFIX_LENGTH, len(digest) + 1, 2)
            if (
                candidate := f"{head}{separator}"
                f"{last[: SKILL_NAME_MAX_LENGTH - length - 1].rstrip('-')}"
                f"-{digest[:length]}"
            )
            not in taken
        )
        taken.add(kept[index])
    return [kept[index] for index in range(len(planned))]


def name_custom_skills(states: Iterable[UserPluginState]) -> CustomSkillNames:
    """The names of the skills of the plugins that can run. A built-in name
    is in the ``onyx`` namespace, which no custom skill can use, so built-ins
    do not take part."""
    # Who keeps a name that two skills still share after the source prefix:
    # a published plugin, of the Organization library or a company
    # marketplace, before others, then the oldest plugin.
    runnable = sorted(
        (state for state in states if state.can_run and state.skill_paths),
        key=lambda state: (not state.published, state.created_at, state.plugin_id),
    )
    # A version is one standalone skill when its only SKILL.md is at the
    # bundle root (``onyx.db.plugin.is_skill_version``).
    standalone = {state.plugin_id: state.skill_paths == ("",) for state in runnable}
    name_counts = Counter(
        (standalone[state.plugin_id], state.plugin_name) for state in runnable
    )
    planned: list[tuple[PluginSkillKey, SkillAddress]] = []
    for state in runnable:
        is_standalone = standalone[state.plugin_id]
        source, label = _source(state)
        prefixed = name_counts[(is_standalone, state.plugin_name)] > 1
        prefix = (source,) if prefixed else ()
        for path, skill_name in zip(state.skill_paths, state.skill_names, strict=True):
            address = _address(
                (*prefix, state.plugin_name)
                if is_standalone
                else (*prefix, state.plugin_name, skill_name),
                label if prefixed else None,
            )
            planned.append(((state.plugin_id, path), address))
    names = unique_names(
        [(address.name, f"{key[0]}/{key[1]}") for key, address in planned]
    )
    return CustomSkillNames(
        addresses={
            key: SkillAddress(
                name=name, folder=skill_folder(name), source=address.source
            )
            for (key, address), name in zip(planned, names, strict=True)
        }
    )
