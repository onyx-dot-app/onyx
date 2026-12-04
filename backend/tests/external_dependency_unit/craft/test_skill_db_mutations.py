from __future__ import annotations

import threading
import time
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from onyx.db.enums import PluginInstallationPolicy, SkillSharePermission
from onyx.db.models import (
    Marketplace,
    Plugin,
    Plugin__User,
    Plugin__UserGroup,
    UserPluginPreference,
)
from onyx.db.plugin import (
    lock_plugin,
    publish_plugin__no_commit,
)
from onyx.db.skill import (
    enable_new_skill__no_commit,
    is_published,
    list_runtime_skills_for_user,
    replace_skill_bundle,
    replace_skill_shares,
    set_skill_enabled_for_user,
    set_skill_installation_policy,
    set_skill_public_permission,
    skill_user_states,
    transfer_skill_ownership,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.features.skill.api import transfer_current_user_skill_ownership
from onyx.server.features.skill.models import TransferSkillOwnershipRequest
from onyx.skills.ingest import IngestedBundle
from onyx.skills.models import PluginSkillContent, PluginVersionContent
from tests.external_dependency_unit.craft.db_helpers import (
    add_user_to_group,
    make_built_in_skill_row,
    make_group,
    make_org_marketplace,
    make_skill,
    make_user,
    set_current_version_validity,
    share_skill_with_group,
    share_skill_with_user,
)


def _direct_share_permissions(
    db_session: Session, skill_id: UUID
) -> dict[UUID, SkillSharePermission]:
    rows = db_session.scalars(
        select(Plugin__User).where(Plugin__User.plugin_id == skill_id)
    ).all()
    return {row.user_id: row.permission for row in rows}


def _group_share_permissions(
    db_session: Session, skill_id: UUID
) -> dict[int, SkillSharePermission]:
    rows = db_session.scalars(
        select(Plugin__UserGroup).where(
            Plugin__UserGroup.plugin_id == skill_id,
            Plugin__UserGroup.permission.is_not(None),
        )
    ).all()
    return {
        row.user_group_id: row.permission for row in rows if row.permission is not None
    }


def test_skill_user_states_resolve_defaults_and_visibility(
    db_session: Session,
) -> None:
    user = make_user(db_session)
    visible_custom = make_skill(db_session, is_public=True)
    hidden_custom = make_skill(db_session, is_public=False)
    invalid_custom = make_skill(
        db_session,
        is_public=True,
        name=f"invalid-{uuid4().hex[:8]}",
    )
    set_current_version_validity(db_session, invalid_custom.id, False)
    built_in = make_built_in_skill_row(
        db_session,
        built_in_skill_id=f"built-in-{uuid4().hex[:8]}",
    )

    states = skill_user_states(
        user,
        [visible_custom.id, hidden_custom.id, invalid_custom.id, built_in.id],
        db_session,
    )

    assert states[visible_custom.id].enabled is False
    assert states[visible_custom.id].can_toggle is True
    assert states[hidden_custom.id].can_toggle is False
    assert states[invalid_custom.id].can_toggle is False
    assert states[built_in.id].enabled is True
    assert states[built_in.id].can_toggle is False


def test_a_new_skill_turns_on_when_another_skill_has_its_name(
    db_session: Session,
) -> None:
    user = make_user(db_session)
    name = f"auto-enable-{uuid4().hex[:8]}"
    first_skill = make_skill(db_session, name=name, is_public=True)
    second_skill = make_skill(
        db_session,
        name=name,
        is_public=True,
        marketplace_id=make_org_marketplace(db_session),
    )

    enable_new_skill__no_commit(first_skill.id, user.id, db_session)
    enable_new_skill__no_commit(second_skill.id, user.id, db_session)

    assert set(
        db_session.scalars(
            select(UserPluginPreference.plugin_id).where(
                UserPluginPreference.user_id == user.id,
                UserPluginPreference.plugin_id.in_([first_skill.id, second_skill.id]),
                UserPluginPreference.enabled.is_(True),
            )
        )
    ) == {first_skill.id, second_skill.id}


def test_private_skill_requires_an_owner(db_session: Session) -> None:
    skill = make_skill(db_session)
    with pytest.raises(IntegrityError, match="ck_private_plugin_has_owner"):
        with db_session.begin_nested():
            skill.author_user_id = None
            db_session.flush()


def test_replace_skill_shares_replaces_requested_share_types(
    db_session: Session,
) -> None:
    old_user = make_user(db_session)
    new_user = make_user(db_session)
    old_group = make_group(db_session)
    new_group = make_group(db_session)
    skill = make_skill(db_session)
    share_skill_with_user(
        db_session,
        skill,
        old_user,
        SkillSharePermission.EDITOR,
    )
    share_skill_with_group(
        db_session,
        skill,
        old_group,
        SkillSharePermission.EDITOR,
    )

    assert _direct_share_permissions(db_session, skill.id) == {
        old_user.id: SkillSharePermission.EDITOR
    }
    assert _group_share_permissions(db_session, skill.id) == {
        old_group.id: SkillSharePermission.EDITOR
    }

    replace_skill_shares(
        skill=skill,
        user_shares={new_user.id: SkillSharePermission.VIEWER},
        group_shares={new_group.id: SkillSharePermission.EDITOR},
        db_session=db_session,
    )

    assert _direct_share_permissions(db_session, skill.id) == {
        new_user.id: SkillSharePermission.VIEWER
    }
    assert _group_share_permissions(db_session, skill.id) == {
        new_group.id: SkillSharePermission.EDITOR
    }


def test_replace_skill_shares_leaves_omitted_share_types_unchanged(
    db_session: Session,
) -> None:
    user = make_user(db_session)
    group = make_group(db_session)
    skill = make_skill(db_session)
    share_skill_with_user(db_session, skill, user, SkillSharePermission.VIEWER)
    share_skill_with_group(db_session, skill, group, SkillSharePermission.EDITOR)

    replace_skill_shares(
        skill=skill,
        user_shares={},
        db_session=db_session,
    )

    assert _direct_share_permissions(db_session, skill.id) == {}
    assert _group_share_permissions(db_session, skill.id) == {
        group.id: SkillSharePermission.EDITOR
    }


def test_replace_skill_shares_names_invalid_group_target(
    db_session: Session,
) -> None:
    skill = make_skill(db_session)

    with pytest.raises(OnyxError) as exc_info:
        replace_skill_shares(
            skill=skill,
            group_shares={-1: SkillSharePermission.VIEWER},
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert exc_info.value.detail == "One or more group share targets do not exist."


def test_replace_skill_shares_names_invalid_user_target(
    db_session: Session,
) -> None:
    skill = make_skill(db_session)

    with pytest.raises(OnyxError) as exc_info:
        replace_skill_shares(
            skill=skill,
            user_shares={uuid4(): SkillSharePermission.VIEWER},
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert exc_info.value.detail == "One or more user share targets do not exist."


def test_transfer_skill_ownership_removes_new_owner_direct_share_and_upgrades_previous_owner(
    db_session: Session,
) -> None:
    previous_owner = make_user(db_session)
    new_owner = make_user(db_session)
    skill = make_skill(db_session, author_user_id=previous_owner.id)
    share_skill_with_user(
        db_session,
        skill,
        previous_owner,
        SkillSharePermission.VIEWER,
    )
    share_skill_with_user(
        db_session,
        skill,
        new_owner,
        SkillSharePermission.EDITOR,
    )

    transfer_skill_ownership(
        skill=skill,
        new_owner_user_id=new_owner.id,
        db_session=db_session,
    )

    assert skill.author_user_id == new_owner.id
    direct_shares = _direct_share_permissions(db_session, skill.id)
    assert direct_shares == {previous_owner.id: SkillSharePermission.EDITOR}


def test_transfer_skill_ownership_does_not_enable_skill_for_new_owner(
    db_session: Session,
) -> None:
    previous_owner = make_user(db_session)
    new_owner = make_user(db_session)
    skill = make_skill(db_session, author_user_id=previous_owner.id)

    transfer_skill_ownership(
        skill=skill,
        new_owner_user_id=new_owner.id,
        db_session=db_session,
    )

    assert skill.author_user_id == new_owner.id
    direct_shares = _direct_share_permissions(db_session, skill.id)
    assert direct_shares == {previous_owner.id: SkillSharePermission.EDITOR}
    preference = db_session.get(
        UserPluginPreference,
        {"user_id": new_owner.id, "plugin_id": skill.id},
    )
    assert preference is None


def test_transfer_skill_ownership_preserves_new_owner_selection(
    db_session: Session,
) -> None:
    previous_owner = make_user(db_session)
    new_owner = make_user(db_session)
    skill = make_skill(
        db_session,
        is_public=True,
        author_user_id=previous_owner.id,
    )
    preference = UserPluginPreference(
        user_id=new_owner.id,
        plugin_id=skill.id,
        enabled=True,
    )
    db_session.add(preference)
    db_session.flush()

    transfer_skill_ownership(
        skill=skill,
        new_owner_user_id=new_owner.id,
        db_session=db_session,
    )

    assert skill.author_user_id == new_owner.id
    assert (
        db_session.get(
            UserPluginPreference,
            {"user_id": new_owner.id, "plugin_id": skill.id},
        )
        is preference
    )


def test_same_name_skills_both_turn_on_and_load_under_their_sources(
    db_session: Session,
) -> None:
    user = make_user(db_session)
    name = f"shared-name-{uuid4().hex[:8]}"
    library_skill = make_skill(db_session, name=name, is_public=True)
    marketplace_id = make_org_marketplace(db_session)
    marketplace_skill = make_skill(
        db_session, name=name, is_public=True, marketplace_id=marketplace_id
    )
    marketplace = db_session.get(Marketplace, marketplace_id)
    assert marketplace is not None

    for skill in (library_skill, marketplace_skill):
        set_skill_enabled_for_user(
            skill_id=skill.id, enabled=True, user=user, db_session=db_session
        )

    assert {
        runtime.id: [folder.name for folder in runtime.folders]
        for runtime in list_runtime_skills_for_user(user=user, db_session=db_session)
        if runtime.name == name
    } == {
        library_skill.id: [f"organization-library:{name}"],
        marketplace_skill.id: [f"{marketplace.name}:{name}"],
    }
    states = skill_user_states(
        user, [library_skill.id, marketplace_skill.id], db_session
    )
    assert all(state.enabled and state.name_in_use is None for state in states.values())


def test_disabling_skill_records_opt_out(db_session: Session) -> None:
    user = make_user(db_session)
    skill = make_skill(db_session, is_public=True)
    set_skill_enabled_for_user(
        skill_id=skill.id,
        enabled=True,
        user=user,
        db_session=db_session,
    )

    set_skill_enabled_for_user(
        skill_id=skill.id,
        enabled=False,
        user=user,
        db_session=db_session,
    )

    preference = db_session.get(
        UserPluginPreference, {"user_id": user.id, "plugin_id": skill.id}
    )
    assert preference is not None
    assert preference.enabled is False


def test_transfer_skill_ownership_self_transfer_preserves_direct_share(
    db_session: Session,
) -> None:
    owner = make_user(db_session)
    skill = make_skill(db_session, author_user_id=owner.id)
    share_skill_with_user(
        db_session,
        skill,
        owner,
        SkillSharePermission.VIEWER,
    )

    transfer_skill_ownership(
        skill=skill,
        new_owner_user_id=owner.id,
        db_session=db_session,
    )

    assert skill.author_user_id == owner.id
    direct_shares = _direct_share_permissions(db_session, skill.id)
    assert direct_shares == {owner.id: SkillSharePermission.VIEWER}


def test_transfer_skill_ownership_rejects_built_in_skill(
    db_session: Session,
) -> None:
    new_owner = make_user(db_session)
    skill = make_built_in_skill_row(
        db_session,
        built_in_skill_id=f"built-in-{new_owner.id.hex[:8]}",
    )

    with pytest.raises(OnyxError) as exc_info:
        transfer_current_user_skill_ownership(
            skill.id,
            TransferSkillOwnershipRequest(new_owner_user_id=new_owner.id),
            user=make_user(db_session, is_admin=True),
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT


def test_transfer_skill_ownership_rejects_missing_new_owner(
    db_session: Session,
) -> None:
    previous_owner = make_user(db_session)
    skill = make_skill(db_session, author_user_id=previous_owner.id)

    with pytest.raises(OnyxError) as exc_info:
        transfer_skill_ownership(
            skill=skill,
            new_owner_user_id=uuid4(),
            db_session=db_session,
        )

    assert exc_info.value.error_code == OnyxErrorCode.INVALID_INPUT
    assert exc_info.value.detail == "New owner user does not exist."


def test_installation_policies_preserve_choices_through_updates(
    db_session: Session,
) -> None:
    user = make_user(db_session)
    skill = make_skill(db_session, is_public=True)
    assert not skill_user_states(user, [skill.id], db_session)[skill.id].enabled
    set_skill_installation_policy(skill, PluginInstallationPolicy.DEFAULT, db_session)
    assert skill_user_states(user, [skill.id], db_session)[skill.id].enabled
    # New users inherit the policy without preference rows.
    newcomer = make_user(db_session)
    assert skill_user_states(newcomer, [skill.id], db_session)[skill.id].enabled
    set_skill_enabled_for_user(
        skill_id=skill.id, enabled=False, user=user, db_session=db_session
    )
    # A save needs edit access; an admin edits the published skill.
    editor = make_user(db_session, is_admin=True)
    replace_skill_bundle(
        skill=skill,
        ingested=IngestedBundle(
            canonical_name=skill.name,
            bundle_file_id="updated-bundle",
            bundle_sha256="new-hash",
            description="Updated",
            content=PluginVersionContent(
                bundle_file_id="updated-bundle",
                bundle_sha256="new-hash",
                is_valid=True,
                file_manifest=[],
                unpacked_size_bytes=0,
                file_count=0,
                skills=[
                    PluginSkillContent(
                        path="",
                        skill_md=None,
                        frontmatter={"name": skill.name, "description": "Updated"},
                    )
                ],
            ),
        ),
        base_version_id=None,
        user=editor,
        skip_if_unchanged=False,
        db_session=db_session,
    )
    assert not skill_user_states(user, [skill.id], db_session)[skill.id].enabled
    assert skill_user_states(newcomer, [skill.id], db_session)[skill.id].enabled
    set_skill_installation_policy(skill, PluginInstallationPolicy.REQUIRED, db_session)
    state = skill_user_states(user, [skill.id], db_session)[skill.id]
    assert state.enabled and not state.can_toggle
    assert skill.id in {
        row.id for row in list_runtime_skills_for_user(user=user, db_session=db_session)
    }
    with pytest.raises(OnyxError):
        set_skill_enabled_for_user(
            skill_id=skill.id, enabled=False, user=user, db_session=db_session
        )
    set_skill_installation_policy(skill, PluginInstallationPolicy.DEFAULT, db_session)
    assert not skill_user_states(user, [skill.id], db_session)[skill.id].enabled
    set_skill_enabled_for_user(
        skill_id=skill.id, enabled=True, user=user, db_session=db_session
    )
    set_skill_installation_policy(skill, None, db_session)
    assert skill_user_states(user, [skill.id], db_session)[skill.id].enabled


@pytest.mark.parametrize(
    "policy", [PluginInstallationPolicy.DEFAULT, PluginInstallationPolicy.REQUIRED]
)
def test_installation_policy_follows_invited_users_and_groups(
    db_session: Session, policy: PluginInstallationPolicy
) -> None:
    owner = make_user(db_session)
    invited = make_user(db_session)
    member = make_user(db_session)
    outsider = make_user(db_session)
    group = make_group(db_session)
    skill = make_skill(db_session, is_public=False, author_user_id=owner.id)
    share_skill_with_user(db_session, skill, invited)
    share_skill_with_group(db_session, skill, group)
    add_user_to_group(db_session, member, group)
    set_skill_installation_policy(skill, policy, db_session)
    for user in (owner, invited, member):
        state = skill_user_states(user, [skill.id], db_session)[skill.id]
        assert state.enabled
        assert state.can_toggle == (policy != PluginInstallationPolicy.REQUIRED)
        assert skill.id in {
            row.id
            for row in list_runtime_skills_for_user(user=user, db_session=db_session)
        }
    assert not skill_user_states(outsider, [skill.id], db_session)[skill.id].enabled
    # An inaccessible required skill cannot suppress an outsider's same-name skill.
    personal = make_skill(db_session, name=skill.name, author_user_id=outsider.id)
    set_skill_enabled_for_user(
        skill_id=personal.id, enabled=True, user=outsider, db_session=db_session
    )
    assert skill_user_states(outsider, [personal.id], db_session)[personal.id].enabled
    replace_skill_shares(
        skill=skill, user_shares={}, group_shares={}, db_session=db_session
    )
    for user in (invited, member):
        assert not skill_user_states(user, [skill.id], db_session)[skill.id].enabled
        assert skill.id not in {
            row.id
            for row in list_runtime_skills_for_user(user=user, db_session=db_session)
        }


def test_toggle_rechecks_a_setting_committed_while_it_waited(
    db_session: Session,
) -> None:
    user = make_user(db_session)
    skill = make_skill(db_session, is_public=True)
    db_session.commit()

    # An admin holds the plugin and makes it REQUIRED, then commits after the
    # toggle read the old setting and started to wait.
    plugin = lock_plugin(skill.id, db_session)
    assert plugin is not None
    plugin.installation_policy = PluginInstallationPolicy.REQUIRED
    db_session.flush()
    holder_pid = db_session.scalar(text("SELECT pg_backend_pid()"))
    errors: list[Exception] = []

    def toggle_off() -> None:
        with Session(bind=db_session.get_bind()) as toggle_session:
            try:
                toggle_session.execute(text("SET LOCAL lock_timeout = '10s'"))
                set_skill_enabled_for_user(
                    skill_id=skill.id,
                    enabled=False,
                    user=user,
                    db_session=toggle_session,
                )
                toggle_session.commit()
            except Exception as error:
                errors.append(error)

    toggler = threading.Thread(target=toggle_off)
    toggler.start()
    try:
        _wait_until_blocked_by(db_session, holder_pid, "The toggle did not wait.")
        db_session.commit()
    finally:
        toggler.join(timeout=15)
    assert not toggler.is_alive(), "The toggle did not finish."
    assert len(errors) == 1
    assert isinstance(errors[0], OnyxError)
    assert errors[0].error_code == OnyxErrorCode.INVALID_INPUT
    assert db_session.get(UserPluginPreference, (user.id, skill.id)) is None


def _wait_until_blocked_by(holder: Session, pid: int, message: str) -> None:
    with Session(bind=holder.get_bind()) as probe:
        deadline = time.monotonic() + 10
        while not probe.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                "WHERE :pid = ANY(pg_blocking_pids(pid)))"
            ),
            {"pid": pid},
        ):
            assert time.monotonic() < deadline, message
            time.sleep(0.05)


def test_publish_rename_retries_when_a_concurrent_write_takes_the_name(
    db_session: Session,
) -> None:
    owner = make_user(db_session)
    name = f"race-{uuid4().hex[:8]}"
    moving = make_skill(db_session, name=name, author_user_id=owner.id)
    make_skill(db_session, name=name, is_public=True)
    db_session.commit()

    # Another transaction publishes a plugin under the first free name and
    # commits while the move waits on it.
    racer = make_skill(db_session, name=f"{name}-2", is_public=True)
    lock_plugin(racer.id, db_session)
    holder_pid = db_session.scalar(text("SELECT pg_backend_pid()"))
    errors: list[Exception] = []

    def publish() -> None:
        with Session(bind=db_session.get_bind()) as publish_session:
            try:
                publish_session.execute(text("SET LOCAL lock_timeout = '10s'"))
                publish_plugin__no_commit(moving.id, "rename", publish_session)
                publish_session.commit()
            except Exception as error:
                errors.append(error)

    publisher = threading.Thread(target=publish)
    publisher.start()
    try:
        _wait_until_blocked_by(db_session, holder_pid, "The publish did not wait.")
        db_session.commit()
    finally:
        db_session.rollback()
        publisher.join(timeout=15)
    assert not publisher.is_alive(), "The publish did not finish."
    assert not errors
    plugin = db_session.get(Plugin, moving.id)
    assert plugin is not None
    db_session.refresh(plugin)
    assert plugin.name == f"{name}-3"


def test_toggle_lock_allows_concurrent_share_foreign_key_read(
    db_session: Session,
) -> None:
    user = make_user(db_session)
    toggled = make_skill(db_session, is_public=True)
    shared = make_skill(db_session, is_public=True)
    db_session.commit()
    set_skill_enabled_for_user(
        skill_id=toggled.id, enabled=True, user=user, db_session=db_session
    )
    # Keep the toggle transaction open while another request inserts a direct share.
    with Session(bind=db_session.get_bind()) as sharing_session:
        sharing_session.execute(text("SET LOCAL lock_timeout = '1s'"))
        sharing_session.add(
            Plugin__User(
                plugin_id=shared.id,
                user_id=user.id,
                permission=SkillSharePermission.VIEWER,
            )
        )
        sharing_session.flush()


def test_creation_serializes_with_toggle_preference_writes(db_session: Session) -> None:
    user = make_user(db_session)
    existing = make_skill(db_session, is_public=True)
    db_session.commit()
    new = make_skill(db_session, name=existing.name, author_user_id=user.id)
    enable_new_skill__no_commit(new.id, user.id, db_session)
    # A toggle cannot pass its user lock while creation's preference is uncommitted.
    with Session(bind=db_session.get_bind()) as toggle_session:
        toggle_session.execute(text("SET LOCAL lock_timeout = '100ms'"))
        with pytest.raises(OperationalError, match="lock timeout") as locked:
            set_skill_enabled_for_user(
                skill_id=existing.id, enabled=True, user=user, db_session=toggle_session
            )
        assert locked.value.statement is not None
        assert "FOR NO KEY UPDATE" in locked.value.statement
    db_session.commit()
    with Session(bind=db_session.get_bind()) as toggle_session:
        set_skill_enabled_for_user(
            skill_id=existing.id, enabled=True, user=user, db_session=toggle_session
        )
        toggle_session.commit()
    states = skill_user_states(user, [existing.id, new.id], db_session)
    assert states[existing.id].enabled and states[new.id].enabled


def test_ownerless_public_skill_stays_published(
    db_session: Session,
) -> None:
    skill = make_skill(db_session, is_public=True)
    with pytest.raises(OnyxError, match="cannot be made private"):
        set_skill_public_permission(
            skill=skill, public_permission=None, db_session=db_session
        )
    assert is_published(skill, db_session)


def test_required_skill_that_cannot_run_does_not_load(
    db_session: Session,
) -> None:
    """A Required skill whose version is not valid does not load. The user's
    own skill with the same name toggles and loads alone."""
    user = make_user(db_session, standard_account=True)
    name = f"app-name-{uuid4().hex[:8]}"
    required = make_skill(db_session, name=name, is_public=True)
    set_skill_installation_policy(
        required, PluginInstallationPolicy.REQUIRED, db_session
    )
    set_current_version_validity(db_session, required.id, False)
    own = make_skill(db_session, name=name, author_user_id=user.id)
    set_current_version_validity(db_session, own.id, True)

    for enabled in (True, False, True):
        set_skill_enabled_for_user(
            skill_id=own.id, enabled=enabled, user=user, db_session=db_session
        )
    assert [
        runtime.id
        for runtime in list_runtime_skills_for_user(user=user, db_session=db_session)
        if runtime.name == name
    ] == [own.id]
