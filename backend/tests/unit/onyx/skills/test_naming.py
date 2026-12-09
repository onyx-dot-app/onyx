import hashlib
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError

from onyx.chat.mention_models import SkillMention
from onyx.db.enums import MarketplaceKind, PluginInstallationPolicy
from onyx.db.plugin_access import UserPluginState
from onyx.skills.models import SKILL_NAME_MAX_LENGTH
from onyx.skills.naming import (
    SkillAddressName,
    built_in_skill_address,
    name_custom_skills,
    name_error,
    name_segment,
    skill_folder,
)

_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _state(
    plugin_name: str,
    skills: dict[str, str],
    *,
    marketplace: str = "My uploads",
    kind: MarketplaceKind = MarketplaceKind.USER_UPLOADS,
    published: bool = False,
    is_author: bool = True,
    owner_email: str | None = None,
    age_days: int = 0,
    can_run: bool = True,
) -> UserPluginState:
    """``skills`` maps each skill path to its frontmatter name."""
    created_at = _START - timedelta(days=age_days)
    return UserPluginState(
        user_id=uuid4(),
        plugin_id=uuid4(),
        installation_policy=PluginInstallationPolicy.AVAILABLE,
        published=published,
        is_author=is_author,
        version_id=uuid4(),
        bundle_file_id=None,
        version_is_valid=True,
        enabled=can_run,
        can_run=can_run,
        created_at=created_at,
        plugin_name=plugin_name,
        marketplace_kind=kind,
        marketplace_name=marketplace,
        marketplace_owner_email=owner_email,
        skill_names=tuple(skills.values()),
        skill_paths=tuple(skills),
        usage=None,
        turned_on=can_run,
        enabled_at=None,
        shared_at=created_at,
    )


def _names(states: list[UserPluginState]) -> dict[tuple[UUID, str], str]:
    return {
        key: address.name
        for key, address in name_custom_skills(states).addresses.items()
    }


def test_plugin_skills_are_namespaced_and_standalone_skills_keep_bare_names() -> None:
    kit = _state("review-kit", {"skills/review": "review"})
    multi = _state("tools", {"skills/a": "lint", "skills/b": "format"})
    standalone = _state("github", {"": "ignored-frontmatter"})

    assert _names([kit, multi, standalone]) == {
        (kit.plugin_id, "skills/review"): "review-kit:review",
        (multi.plugin_id, "skills/a"): "tools:lint",
        (multi.plugin_id, "skills/b"): "tools:format",
        (standalone.plugin_id, ""): "github",
    }
    address = name_custom_skills([kit]).addresses[(kit.plugin_id, "skills/review")]
    assert (address.folder, address.source) == ("review-kit--review", None)


def test_colliding_plugins_and_standalone_skills_get_their_source() -> None:
    acme = _state(
        "review-kit",
        {"skills/review": "review"},
        marketplace="Acme Tools",
        kind=MarketplaceKind.GITHUB,
        published=True,
    )
    other = _state(
        "review-kit",
        {"skills/review": "review"},
        marketplace="other-market",
        kind=MarketplaceKind.GITHUB,
        published=True,
    )
    mine = _state("notes", {"": "notes"})
    library = _state(
        "notes",
        {"": "notes"},
        marketplace="Organization library",
        kind=MarketplaceKind.ORGANIZATION_LIBRARY,
        published=True,
    )
    shared = _state(
        "notes", {"": "notes"}, is_author=False, owner_email="Alice.B@acme.com"
    )
    # A plugin and a standalone skill with one name do not collide.
    plugin_named_notes = _state("notes", {"skills/x": "x"})

    names = name_custom_skills([acme, other, mine, library, shared, plugin_named_notes])

    assert {key: address.name for key, address in names.addresses.items()} == {
        (acme.plugin_id, "skills/review"): "acme-tools:review-kit:review",
        (other.plugin_id, "skills/review"): "other-market:review-kit:review",
        (mine.plugin_id, ""): "uploads:notes",
        (library.plugin_id, ""): "organization-library:notes",
        (shared.plugin_id, ""): "alice-b:notes",
        (plugin_named_notes.plugin_id, "skills/x"): "notes:x",
    }
    assert names.addresses[(mine.plugin_id, "")].source == "My uploads"
    assert names.addresses[(shared.plugin_id, "")].source == "Alice.B@acme.com"
    assert names.addresses[(acme.plugin_id, "skills/review")].source == "Acme Tools"


def test_a_clash_that_survives_the_prefix_suffixes_all_but_the_first() -> None:
    def copy(*, published: bool, age_days: int) -> UserPluginState:
        return _state(
            "kit",
            {"skills/a": "a", "skills/b": "b"},
            marketplace="Acme",
            kind=MarketplaceKind.GITHUB,
            published=published,
            age_days=age_days,
        )

    personal = copy(published=False, age_days=10)
    company = copy(published=True, age_days=0)
    older_personal = copy(published=False, age_days=20)

    names = name_custom_skills([personal, company, older_personal])

    # Every skill loads. The company copy keeps the plain names; each other
    # copy gets a suffix of 6 hex characters on its last segment.
    assert len(names.addresses) == 6
    assert names.addresses[(company.plugin_id, "skills/a")].name == "acme:kit:a"
    assert names.addresses[(company.plugin_id, "skills/b")].name == "acme:kit:b"
    for plugin in (personal, older_personal):
        for path, skill in (("skills/a", "a"), ("skills/b", "b")):
            address = names.addresses[(plugin.plugin_id, path)]
            assert re.fullmatch(rf"acme:kit:{skill}-[0-9a-f]{{6}}", address.name)
            assert address.folder == address.name.replace(":", "--")
            assert address.source == "Acme"
    assert len({address.name for address in names.addresses.values()}) == 6

    # The suffix depends only on the plugin and path, so it stays the same
    # when other plugins come and go.
    again = name_custom_skills([older_personal, company, personal])
    assert again.addresses == names.addresses

    # Without the company copy, the oldest personal copy keeps the names.
    names = name_custom_skills([personal, older_personal])
    assert names.addresses[(older_personal.plugin_id, "skills/a")].name == "acme:kit:a"
    assert names.addresses[(personal.plugin_id, "skills/a")].name.startswith(
        "acme:kit:a-"
    )


def test_two_skills_of_one_plugin_with_one_name_both_load() -> None:
    plugin = _state("kit", {"skills/deploy": "deploy", "skills/zz": "deploy"})

    names = _names([plugin])

    assert names[(plugin.plugin_id, "skills/deploy")] == "kit:deploy"
    assert re.fullmatch(
        r"kit:deploy-[0-9a-f]{6}", names[(plugin.plugin_id, "skills/zz")]
    )


def test_a_skill_keeps_a_name_that_a_command_of_its_plugin_also_has() -> None:
    plugin = _state(
        "kit", {"onyx-commands/deploy": "deploy", "skills/deploy": "deploy"}
    )

    names = _names([plugin])

    assert names[(plugin.plugin_id, "skills/deploy")] == "kit:deploy"
    assert re.fullmatch(
        r"kit:deploy-[0-9a-f]{6}", names[(plugin.plugin_id, "onyx-commands/deploy")]
    )


def test_a_suffix_never_takes_a_name_that_another_skill_has() -> None:
    plugin = _state("kit", {"skills/a": "a", "skills/b": "a"})
    digest = hashlib.sha256(f"{plugin.plugin_id}/skills/b".encode()).hexdigest()
    # A third skill already has the name that the clashing skill would get.
    plugin = plugin.model_copy(
        update={
            "skill_paths": ("skills/a", "skills/b", "skills/c"),
            "skill_names": ("a", "a", f"a-{digest[:6]}"),
        }
    )

    names = _names([plugin])

    assert names == {
        (plugin.plugin_id, "skills/a"): "kit:a",
        (plugin.plugin_id, "skills/b"): f"kit:a-{digest[:8]}",
        (plugin.plugin_id, "skills/c"): f"kit:a-{digest[:6]}",
    }


def test_a_suffix_keeps_a_long_segment_within_the_length_limit() -> None:
    long_name = "a" * SKILL_NAME_MAX_LENGTH
    plugin = _state("kit", {"skills/x": long_name, "skills/y": long_name})

    name = _names([plugin])[(plugin.plugin_id, "skills/y")]

    last = name.split(":")[-1]
    assert len(last) == SKILL_NAME_MAX_LENGTH
    assert re.fullmatch(r"a+-[0-9a-f]{6}", last)


def test_a_plugin_that_cannot_run_takes_no_name_and_causes_no_prefix() -> None:
    running = _state("kit", {"skills/a": "a"})
    off = _state("kit", {"skills/a": "a"}, marketplace="m", kind=MarketplaceKind.GITHUB)
    off = off.model_copy(update={"can_run": False})

    assert _names([running, off]) == {(running.plugin_id, "skills/a"): "kit:a"}


def test_built_ins_are_in_the_onyx_namespace() -> None:
    assert built_in_skill_address("pptx", "", "pptx").name == "onyx:pptx"
    assert built_in_skill_address("pptx", "", "pptx").folder == "onyx--pptx"
    assert (
        built_in_skill_address("research", "skills/plan", "plan").name
        == "onyx:research:plan"
    )


def test_each_name_has_its_own_one_segment_folder() -> None:
    assert skill_folder("acme:kit:review") == "acme--kit--review"
    longest = f"{'a' * 64}:{'b' * 64}:{'c' * 64}"
    assert skill_folder(longest) == longest.replace(":", "--")
    # A segment never holds "--", so different names never share a folder.
    assert skill_folder("a-b:c") != skill_folder("a:b-c")
    assert "/" not in skill_folder(longest)


def test_source_segment_of_a_name() -> None:
    assert name_segment("Acme Tools!", "marketplace") == "acme-tools"
    assert name_segment("日本", "marketplace") == "marketplace"


def test_no_source_prefix_takes_a_reserved_namespace() -> None:
    def runnable(marketplace: str, **fields: object) -> UserPluginState:
        return _state("notes", {"": "notes"}, marketplace=marketplace).model_copy(
            update=fields
        )

    onyx_market = runnable("  --Onyx--  ", marketplace_kind=MarketplaceKind.GITHUB)
    uploads_market = runnable("Uploads", marketplace_kind=MarketplaceKind.GITHUB)
    onyx_sharer = runnable(
        "My uploads", is_author=False, marketplace_owner_email="onyx@company.com"
    )
    uploads_sharer = runnable(
        "My uploads", is_author=False, marketplace_owner_email="uploads@company.com"
    )
    mine = runnable("My uploads")

    assert set(
        _names(
            [onyx_market, uploads_market, onyx_sharer, uploads_sharer, mine]
        ).values()
    ) == {
        "onyx-marketplace:notes",
        "uploads-marketplace:notes",
        "onyx-user:notes",
        "uploads-user:notes",
        "uploads:notes",
    }


@pytest.mark.parametrize("name", ["onyx", "Bad Name", "a" * 65, "kit:review"])
def test_name_error_refuses_the_onyx_namespace_and_other_grammar(name: str) -> None:
    assert name_error(name, f"name '{name}'") is not None


def test_name_error_accepts_a_segment() -> None:
    assert name_error("review-kit", "name 'review-kit'") is None


class _Named(BaseModel):
    name: SkillAddressName


@pytest.mark.parametrize(
    "name",
    [
        "review",
        "review-kit:review",
        "acme:review-kit:review",
        "onyx:pptx",
        f"{'a' * 64}:{'b' * 64}",
    ],
)
def test_address_grammar_accepts_one_to_three_segments(name: str) -> None:
    assert _Named(name=name).name == name
    assert SkillMention(name=name).name == name


@pytest.mark.parametrize(
    "name",
    [
        "a:b:c:d",
        "Review",
        "kit:",
        ":kit",
        "kit::review",
        "a--b",
        "kit:re view",
        "a" * 65,
        f"kit:{'b' * 65}",
    ],
)
def test_address_grammar_refuses_other_names(name: str) -> None:
    with pytest.raises(ValidationError):
        _Named(name=name)
