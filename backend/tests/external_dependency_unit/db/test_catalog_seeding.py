import io
from collections.abc import Generator
from contextlib import nullcontext
from unittest.mock import patch
from uuid import UUID
from zipfile import ZipFile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.configs.constants import DEFAULT_PERSONA_ID
from onyx.db.enums import LinkValue, Permission
from onyx.db.integration import delete_integration__no_commit
from onyx.db.models import (
    Integration,
    KVStore,
    Persona,
    Persona__Integration,
    Persona__Tool,
    Plugin,
    PluginVersion,
    User,
    UserIntegrationPreference,
    UserPluginPreference,
)
from onyx.db.seeding import catalog, catalog_bundles, chat_history_seeding
from onyx.db.seeding.models import WorkspaceSeedRequest
from onyx.db.seeding.workspace import change_workspace
from onyx.db.skill import delete_skill
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.plugin_needs import needs_of_versions
from onyx.integrations.service import list_member_integrations
from onyx.skills.content import read_skill_bundle_blob
from tests.external_dependency_unit.conftest import create_test_user
from tests.external_dependency_unit.permission_grants import grant_through_group

ALL = {"plugins", "skills", "integrations"}


@pytest.fixture
def db(db_session: Session) -> Generator[Session]:
    with (
        Session(
            db_session.connection(), join_transaction_mode="create_savepoint"
        ) as session,
        patch.object(catalog, "LOCAL_SEEDING", True),
        patch.object(chat_history_seeding, "LOCAL_SEEDING", True),
        patch.object(
            catalog_bundles,
            "get_session_with_current_tenant",
            return_value=nullcontext(session),
        ),
        patch(
            "onyx.skills.validation.get_default_file_store",
            side_effect=AssertionError("Unexpected storage access"),
        ),
    ):
        yield session


@pytest.fixture
def owner(db: Session) -> User:
    user = create_test_user(db, "catalog-owner", assign_default_group=False)
    grant_through_group(
        db,
        user,
        [
            Permission.ADD_AGENTS,
            Permission.CREATE_INTEGRATIONS,
            Permission.CREATE_PLUGINS,
            Permission.BASIC_ACCESS,
        ],
    )
    return user


def test_catalog_round_trip(db: Session, owner: User) -> None:
    other = create_test_user(db, "catalog-other", assign_default_group=False)
    with patch(
        "socket.getaddrinfo", side_effect=AssertionError("Unexpected network call")
    ):
        catalog.apply_catalog(db, owner, ALL, "populated")
        db.commit()
    ids = catalog.catalog_ids(db, owner)
    assert {key: len(values) for key, values in ids.items()} == dict.fromkeys(ALL, 5)
    catalog.apply_catalog(db, owner, ALL, "populated")
    assert catalog.catalog_ids(db, owner) == ids
    assert not any(catalog.catalog_ids(db, other).values())
    assert set(ids["integrations"]) <= {
        str(i.id) for i in list_member_integrations(owner, db)
    }
    assert not set(ids["integrations"]) & {
        str(i.id) for i in list_member_integrations(other, db)
    }
    assert (
        list(
            db.scalars(
                select(UserIntegrationPreference.enabled).where(
                    UserIntegrationPreference.integration_id.in_(
                        [int(i) for i in ids["integrations"]]
                    )
                )
            )
        )
        == [False] * 5
    )
    plugins = [UUID(i) for i in ids["plugins"] + ids["skills"]]
    assert (
        list(
            db.scalars(
                select(UserPluginPreference.enabled).where(
                    UserPluginPreference.plugin_id.in_(plugins)
                )
            )
        )
        == [False] * 10
    )
    versions = list(
        db.scalars(select(PluginVersion).where(PluginVersion.plugin_id.in_(plugins)))
    )
    assert len(versions) > 10
    needs = needs_of_versions(owner, [v.id for v in versions], db)
    assert any(len(n) == 2 for n in needs.values())
    assert {
        str(n.integration_id)
        for group in needs.values()
        for n in group
        if n.integration_id
    } == set(ids["integrations"])
    blobs = []
    for v in versions:
        assert v.bundle_file_id
        blobs.append(v.bundle_file_id)
        with ZipFile(
            io.BytesIO(read_skill_bundle_blob(v.bundle_file_id, "demo"))
        ) as archive:
            assert "README.md" in archive.namelist()
            assert any(f.endswith("SKILL.md") for f in archive.namelist())
    with (
        patch.object(chat_history_seeding, "LOCAL_SEEDING", False),
        pytest.raises(OnyxError),
    ):
        read_skill_bundle_blob(blobs[0], "demo")
    catalog.clear_catalog(db, other, ALL)
    assert catalog.catalog_ids(db, owner) == ids
    catalog.clear_catalog(db, owner, ALL)
    assert not any(catalog.catalog_ids(db, owner).values())
    assert not db.scalar(select(Plugin.id).where(Plugin.id.in_(plugins)))
    assert not db.scalar(select(KVStore.key).where(KVStore.key.in_(blobs)))
    assert not db.scalar(
        select(Integration.id).where(
            Integration.id.in_([int(i) for i in ids["integrations"]])
        )
    )
    with pytest.raises(OnyxError):
        read_skill_bundle_blob(blobs[0], "demo")


def test_edits_survive_clear(db: Session, owner: User) -> None:
    catalog.apply_catalog(db, owner, ALL, "restricted")
    ids = catalog.catalog_ids(db, owner)
    plugin = db.get(Plugin, UUID(ids["plugins"][0]))
    integration = db.get(Integration, catalog.first_demo_integration_id(db, owner))
    assert plugin and integration
    rest = db.get_one(Integration, int(ids["integrations"][1]))
    tool_id = rest.tool_id
    assert tool_id
    db.add(Persona__Tool(persona_id=DEFAULT_PERSONA_ID, tool_id=tool_id))
    plugin.name = "custom-toolkit"
    integration.description = "Custom instructions"
    db.flush()
    catalog.clear_catalog(db, owner, ALL)
    assert db.get(Persona__Tool, (DEFAULT_PERSONA_ID, tool_id))
    assert db.get(Plugin, plugin.id) == plugin
    assert db.get(Integration, integration.id) == integration

    catalog.apply_catalog(db, owner, ALL, "restricted")
    ids = catalog.catalog_ids(db, owner)
    assert {key: len(values) for key, values in ids.items()} == dict.fromkeys(ALL, 5)
    catalog.clear_catalog(db, owner, ALL)
    assert db.get_one(Plugin, plugin.id).name == "custom-toolkit"
    assert db.get_one(Integration, integration.id).description == "Custom instructions"
    assert db.get(Persona__Tool, (DEFAULT_PERSONA_ID, tool_id))


def test_replace_presets(db: Session, owner: User) -> None:
    catalog.apply_catalog(db, owner, ALL, "degraded")
    catalog.apply_catalog(db, owner, ALL, "large")
    ids = catalog.catalog_ids(db, owner)
    assert {key: len(values) for key, values in ids.items()} == dict.fromkeys(ALL, 25)
    catalog.clear_catalog(db, owner, ALL)


def test_manual_delete_keeps_shared_demo_blobs(db: Session, owner: User) -> None:
    catalog.apply_catalog(db, owner, {"skills"}, "populated")
    ids = catalog.catalog_ids(db, owner)["skills"]
    first, second = (db.get(Plugin, UUID(key)) for key in ids[:2])
    assert first and second
    original = db.get(PluginVersion, first.current_version_id)
    copied = db.get(PluginVersion, second.current_version_id)
    assert original and copied and original.bundle_file_id
    key = original.bundle_file_id
    copied.bundle_file_id = key
    db.flush()
    assert delete_skill(first, db) == []
    assert db.get(KVStore, key)
    assert delete_skill(second, db) == []
    assert db.get(KVStore, key) is None


@pytest.mark.parametrize("scoped", [True, False])
def test_workspace_clear_removes_real_demo_integrations_and_agent_links(
    db: Session, owner: User, scoped: bool
) -> None:
    seed = WorkspaceSeedRequest(scope="all", action="seed", preset="populated")
    ids = change_workspace(db, owner, seed).ids
    agents = [int(key) for key in ids["agents"]]
    integrations = [int(key) for key in ids["integrations"]]
    assert db.get(Persona__Integration, (agents[0], integrations[0]))
    if scoped:
        clear = seed.model_copy(update={"scope": "integrations", "action": "clear"})
        state = change_workspace(db, owner, clear)
        assert state.ids["agents"] == ids["agents"]
        assert not db.scalar(
            select(Integration.id).where(Integration.id.in_(integrations))
        )
        assert not db.scalar(
            select(Persona__Integration.persona_id).where(
                Persona__Integration.persona_id.in_(agents)
            )
        )
    change_workspace(db, owner, seed.model_copy(update={"action": "clear"}))
    assert not db.scalar(select(Integration.id).where(Integration.id.in_(integrations)))
    assert not db.scalar(
        select(Persona.id).where(Persona.id.in_(agents), Persona.deleted.is_(False))
    )


@pytest.mark.parametrize("edit", ["agent", "integration", "link"])
def test_scoped_clear_keeps_edited_demo_links(
    db: Session, owner: User, edit: str
) -> None:
    seed = WorkspaceSeedRequest(scope="all", action="seed", preset="populated")
    ids = change_workspace(db, owner, seed).ids
    agent = db.get_one(Persona, int(ids["agents"][0]))
    integration = db.get_one(Integration, int(ids["integrations"][0]))
    key = (agent.id, integration.id)
    link = db.get_one(Persona__Integration, key)
    if edit == "agent":
        agent.description = "My instructions"
    elif edit == "integration":
        integration.description = "Edited integration"
    else:
        link.default_policy = LinkValue.BLOCKED
    db.commit()
    clear = seed.model_copy(update={"scope": "integrations", "action": "clear"})
    change_workspace(db, owner, clear)
    assert db.get(Persona__Integration, key) is not None
    assert db.get(Integration, key[1])
    assert not agent.deleted


def test_reseed_repairs_only_missing_catalog_entries(db: Session, owner: User) -> None:
    catalog.apply_catalog(db, owner, ALL, "populated")
    db.commit()
    before = catalog.catalog_ids(db, owner)
    removed = {}
    for scope in ("skills", "plugins"):
        plugin = db.get_one(Plugin, UUID(before[scope][2]))
        removed[scope] = plugin.name
        delete_skill(plugin, db)
    integration = db.get_one(Integration, int(before["integrations"][2]))
    removed["integrations"] = integration.name
    delete_integration__no_commit(integration, db)
    preserved = db.get_one(Plugin, UUID(before["skills"][0]))
    preserved.name = "my-edits"
    db.commit()

    catalog.apply_catalog(db, owner, ALL, "populated")
    db.commit()
    repaired = catalog.catalog_ids(db, owner)
    for scope in ALL:
        assert len(repaired[scope]) == len(before[scope])
        assert set(before[scope]) - set(repaired[scope]) == {before[scope][2]}
        (new_id,) = set(repaired[scope]) - set(before[scope])
        replacement = (
            db.get_one(Integration, int(new_id))
            if scope == "integrations"
            else db.get_one(Plugin, UUID(new_id))
        )
        assert replacement.name == removed[scope]
    catalog.apply_catalog(db, owner, ALL, "populated")
    assert catalog.catalog_ids(db, owner) == repaired
    catalog.clear_catalog(db, owner, ALL)
    assert db.get_one(Plugin, preserved.id).name == "my-edits"
    assert not any(catalog.catalog_ids(db, owner).values())


def test_clear_original_catalog_map(db: Session, owner: User) -> None:
    catalog.apply_catalog(db, owner, {"skills"}, "populated")
    ids = catalog.catalog_ids(db, owner)["skills"]
    state = db.get_one(KVStore, f"dev/catalog/{owner.id}/skills")
    state.value = {
        "preset": "populated",
        **dict(catalog._Catalog.model_validate(state.value).entries),
    }
    db.commit()
    catalog.clear_catalog(db, owner, {"skills"})
    assert not db.scalar(
        select(Plugin.id).where(Plugin.id.in_([UUID(key) for key in ids]))
    )


@pytest.mark.parametrize("collection", ["plugins", "skills", "integrations"])
def test_partial_original_catalog_map(
    db: Session, owner: User, collection: str
) -> None:
    scope = {collection}
    catalog.apply_catalog(db, owner, scope, "populated")
    state = db.get_one(KVStore, f"dev/catalog/{owner.id}/{collection}")
    entries = catalog._Catalog.model_validate(state.value).entries
    state.value = {"preset": "populated", **dict(reversed(entries))}
    missing = entries[1][0]
    if collection == "integrations":
        removed = db.get_one(Integration, int(missing))
        title = removed.name
        delete_integration__no_commit(removed, db)
    else:
        plugin = db.get_one(Plugin, UUID(missing))
        title = plugin.name
        delete_skill(plugin, db)
    db.flush()
    catalog.apply_catalog(db, owner, scope, "populated")
    repaired = catalog.catalog_ids(db, owner)[collection]
    assert repaired[:1] + repaired[2:] == [key for key, _ in entries if key != missing]
    replacement = repaired[1]
    if collection == "integrations":
        assert db.get_one(Integration, int(replacement)).name == title
    else:
        assert db.get_one(Plugin, UUID(replacement)).name == title


def test_partial_original_catalog_with_edits_requires_reset(
    db: Session, owner: User
) -> None:
    catalog.apply_catalog(db, owner, {"plugins"}, "populated")
    state = db.get_one(KVStore, f"dev/catalog/{owner.id}/plugins")
    entries = catalog._Catalog.model_validate(state.value).entries
    state.value = {"preset": "populated", **dict(reversed(entries))}
    edited = db.get_one(Plugin, UUID(entries[0][0]))
    edited.name = "some-other-name"
    delete_skill(db.get_one(Plugin, UUID(entries[1][0])), db)
    db.flush()
    with pytest.raises(ValueError, match="Reset"):
        catalog.apply_catalog(db, owner, {"plugins"}, "populated")
    catalog.clear_catalog(db, owner, {"plugins"})
    assert db.get_one(Plugin, edited.id).name == "some-other-name"
    assert not catalog.catalog_ids(db, owner)["plugins"]


def test_catalog_uses_normal_plugin_preferences(db: Session, owner: User) -> None:
    from onyx.server.features.skill.api import set_skill_enabled_for_current_user
    from onyx.server.features.skill.models import SkillEnableRequest

    for scope in ("skills", "integrations", "plugins"):
        workspace = change_workspace(
            db,
            owner,
            WorkspaceSeedRequest(scope=scope, action="seed", preset="populated"),
        )
        assert not workspace.records
    ids = catalog.catalog_ids(db, owner)
    for scope in ("skills", "plugins"):
        plugin_id = UUID(ids[scope][0])
        for enabled in (True, False):
            detail = set_skill_enabled_for_current_user(
                plugin_id, SkillEnableRequest(enabled=enabled), owner, db
            )
            assert detail.enabled is enabled
            assert detail.can_toggle
            assert detail.integration_ids == (
                [int(ids["integrations"][0])] if scope == "plugins" else []
            )
            assert not any(
                db.scalars(
                    select(UserIntegrationPreference.enabled).where(
                        UserIntegrationPreference.integration_id.in_(
                            [int(key) for key in ids["integrations"]]
                        )
                    )
                )
            )
