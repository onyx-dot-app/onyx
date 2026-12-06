"""The install setting, choice, version and skill names of each user
(``load_user_plugin_states``, ``name_custom_skills``), read for many users and
plugins at one time.

Group settings and company settings are written directly, so each case sets
up only the rows it needs. Each test rolls its transaction back."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session

from onyx.db import skill as skill_module
from onyx.db.enums import (
    MarketplaceKind,
    PluginInstallationPolicy,
    SkillSharePermission,
)
from onyx.db.models import (
    Marketplace,
    Plugin,
    PluginSkill,
    PluginVersion,
    User,
    UserGroup,
    UserPluginPreference,
)
from onyx.db.plugin import (
    get_or_create_organization_library__no_commit,
    set_plugin_preferences__no_commit,
)
from onyx.db.plugin_access import UserPluginState, load_user_plugin_states
from onyx.db.skill import (
    SkillValidityUpdate,
    list_chat_skills,
    list_runtime_skills_for_user,
    set_skill_public_permission,
    skill_user_states,
)
from onyx.file_store.file_store import FileStore
from onyx.server.features.sandbox.models import CHAT_SKILLS_PATH
from onyx.skills import skill_files
from onyx.skills.metadata import parse_skill_md_frontmatter
from onyx.skills.models import SkillNameInUse
from tests.external_dependency_unit.craft.db_helpers import (
    add_user_to_group,
    make_group,
    make_skill,
    make_user,
    set_current_version_validity,
    set_plugin_created_at,
    share_plugin_with_group,
    share_plugin_with_user,
)

REQUIRED = PluginInstallationPolicy.REQUIRED
DEFAULT = PluginInstallationPolicy.DEFAULT
AVAILABLE = PluginInstallationPolicy.AVAILABLE
NOT_AVAILABLE = PluginInstallationPolicy.NOT_AVAILABLE


def _set_company_setting(
    db_session: Session, skill: Plugin, policy: PluginInstallationPolicy | None
) -> None:
    db_session.execute(
        update(Plugin).where(Plugin.id == skill.id).values(installation_policy=policy)
    )
    db_session.flush()


def _member_of(db_session: Session, *groups: UserGroup) -> User:
    user = make_user(db_session, standard_account=True)
    for group in groups:
        add_user_to_group(db_session, user, group)
    return user


def _states(
    db_session: Session, users: list[User], skills: list[Plugin]
) -> dict[tuple[UUID, UUID], UserPluginState]:
    db_session.expire_all()
    return {
        (state.user_id, state.plugin_id): state
        for state in load_user_plugin_states(
            [user.id for user in users],
            db_session,
            plugin_ids=[skill.id for skill in skills],
        )
    }


def _setting(state: UserPluginState | None) -> PluginInstallationPolicy | None:
    """The setting the user gets, or None when the user cannot see it."""
    return state.installation_policy if state else None


@pytest.fixture
def organization_library(db_session: Session) -> Iterator[Marketplace]:
    library = db_session.get(
        Marketplace, get_or_create_organization_library__no_commit(db_session)
    )
    assert library is not None
    original = library.default_installation_policy
    try:
        yield library
    finally:
        library.default_installation_policy = original
        db_session.flush()


def test_truth_table_for_many_users_and_plugins_in_one_query(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    """Company REQUIRED, group A NOT_AVAILABLE. Group B has no setting on
    the first plugin and AVAILABLE on the second. Default groups (Basic) do
    not count, so a user in no other group gets the company setting."""
    owner = make_user(db_session, standard_account=True)
    group_a = make_group(db_session)
    group_b = make_group(db_session)
    b_no_setting = make_skill(db_session, author_user_id=owner.id, is_public=True)
    b_available = make_skill(db_session, author_user_id=owner.id, is_public=True)
    for skill, b_setting in ((b_no_setting, None), (b_available, AVAILABLE)):
        _set_company_setting(db_session, skill, REQUIRED)
        share_plugin_with_group(db_session, skill.id, group_a.id, None, NOT_AVAILABLE)
        share_plugin_with_group(db_session, skill.id, group_b.id, None, b_setting)
    a_only = _member_of(db_session, group_a)
    b_only = _member_of(db_session, group_b)
    both = _member_of(db_session, group_a, group_b)
    no_group = _member_of(db_session)

    states = _states(
        db_session, [a_only, b_only, both, no_group], [b_no_setting, b_available]
    )

    assert len(states) == 6
    expected = {
        (a_only, b_no_setting): None,
        (b_only, b_no_setting): REQUIRED,
        (both, b_no_setting): REQUIRED,
        (no_group, b_no_setting): REQUIRED,
        (a_only, b_available): None,
        (b_only, b_available): AVAILABLE,
        (both, b_available): AVAILABLE,
        (no_group, b_available): REQUIRED,
    }
    for (user, skill), setting in expected.items():
        state = states.get((user.id, skill.id))
        assert _setting(state) == setting, (user.email, skill.name)
        assert (state is not None and state.enabled) == (setting == REQUIRED)


def test_a_plugin_with_no_setting_takes_its_marketplace_default(
    db_session: Session,
    organization_library: Marketplace,
    test_user: User,  # noqa: ARG001
) -> None:
    owner = make_user(db_session, standard_account=True)
    member = make_user(db_session, standard_account=True)
    no_setting = make_skill(db_session, author_user_id=owner.id, is_public=True)
    own_setting = make_skill(db_session, author_user_id=owner.id, is_public=True)
    _set_company_setting(db_session, no_setting, None)
    _set_company_setting(db_session, own_setting, AVAILABLE)

    for default in (DEFAULT, AVAILABLE, NOT_AVAILABLE):
        organization_library.default_installation_policy = default
        db_session.flush()
        states = _states(db_session, [member], [no_setting, own_setting])
        follows = states.get((member.id, no_setting.id))
        assert _setting(follows) == (None if default == NOT_AVAILABLE else default)
        assert (follows is not None and follows.enabled) == (default == DEFAULT)
        assert _setting(states.get((member.id, own_setting.id))) == AVAILABLE


def test_direct_share_gives_available_also_past_a_group_not_available(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    """H7: a direct share gives at least AVAILABLE, with any company setting
    and past a group NOT_AVAILABLE. A group row with no permission gives no
    access and does not make the group's members share recipients."""
    owner = make_user(db_session, standard_account=True)
    group_a = make_group(db_session)
    published = make_skill(db_session, author_user_id=owner.id, is_public=True)
    _set_company_setting(db_session, published, REQUIRED)
    share_plugin_with_group(db_session, published.id, group_a.id, None, NOT_AVAILABLE)
    hidden_company = make_skill(db_session, author_user_id=owner.id, is_public=True)
    _set_company_setting(db_session, hidden_company, NOT_AVAILABLE)

    direct_in_a = _member_of(db_session, group_a)
    direct_only = _member_of(db_session)
    a_only = _member_of(db_session, group_a)
    for skill in (published, hidden_company):
        share_plugin_with_user(
            db_session, skill.id, direct_in_a.id, SkillSharePermission.VIEWER
        )
        share_plugin_with_user(
            db_session, skill.id, direct_only.id, SkillSharePermission.VIEWER
        )

    states = _states(
        db_session,
        [direct_in_a, direct_only, a_only, owner],
        [published, hidden_company],
    )
    assert _setting(states.get((direct_in_a.id, published.id))) == AVAILABLE
    assert _setting(states.get((a_only.id, published.id))) is None
    assert _setting(states.get((direct_only.id, published.id))) == REQUIRED
    assert _setting(states.get((direct_in_a.id, hidden_company.id))) == AVAILABLE
    assert _setting(states.get((direct_only.id, hidden_company.id))) == AVAILABLE
    assert _setting(states.get((a_only.id, hidden_company.id))) is None
    # The owner still sees the plugin and can turn it on.
    assert _setting(states.get((owner.id, hidden_company.id))) == AVAILABLE

    private = make_skill(db_session, author_user_id=owner.id)
    group_g = make_group(db_session)
    member_g = _member_of(db_session, group_g)
    share_plugin_with_group(
        db_session, private.id, group_g.id, SkillSharePermission.VIEWER, None
    )
    assert (member_g.id, private.id) in _states(db_session, [member_g], [private])

    # A group row with no permission holds only a setting.
    share_plugin_with_group(db_session, private.id, group_g.id, None, REQUIRED)
    assert not _states(db_session, [member_g], [private])


def test_choices_under_each_setting(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    """REQUIRED ignores an opt-out. DEFAULT is on until the user opts out.
    AVAILABLE is on only after an opt-in. NOT_AVAILABLE hides the plugin and
    ignores a saved choice, but keeps it."""
    owner = make_user(db_session, standard_account=True)
    user = make_user(db_session, standard_account=True)
    skills = {
        policy: make_skill(db_session, author_user_id=owner.id, is_public=True)
        for policy in (REQUIRED, DEFAULT, AVAILABLE, NOT_AVAILABLE)
    }
    for policy, skill in skills.items():
        _set_company_setting(db_session, skill, policy)

    def enabled() -> dict[PluginInstallationPolicy, bool]:
        states = _states(db_session, [user], list(skills.values()))
        return {
            policy: (user.id, skill.id) in states
            and states[(user.id, skill.id)].enabled
            for policy, skill in skills.items()
        }

    assert enabled() == {
        REQUIRED: True,
        DEFAULT: True,
        AVAILABLE: False,
        NOT_AVAILABLE: False,
    }
    set_plugin_preferences__no_commit(
        user.id, [skills[REQUIRED].id, skills[DEFAULT].id], False, db_session
    )
    set_plugin_preferences__no_commit(
        user.id, [skills[AVAILABLE].id, skills[NOT_AVAILABLE].id], True, db_session
    )
    assert enabled() == {
        REQUIRED: True,
        DEFAULT: False,
        AVAILABLE: True,
        NOT_AVAILABLE: False,
    }
    saved = db_session.get(UserPluginPreference, (user.id, skills[NOT_AVAILABLE].id))
    assert saved is not None and saved.enabled
    # The saved choice counts again once the plugin is not hidden.
    _set_company_setting(db_session, skills[NOT_AVAILABLE], AVAILABLE)
    assert enabled()[NOT_AVAILABLE]


def _current_bundle_file_id(db_session: Session, plugin: Plugin) -> str | None:
    db_session.refresh(plugin)
    current = db_session.get(PluginVersion, plugin.current_version_id)
    assert current is not None
    return current.bundle_file_id


def _add_draft_version(db_session: Session, skill: Plugin) -> UUID:
    """Version 2, which only moves current_version_id, as an edit of a
    published plugin does."""
    current = db_session.get(PluginVersion, skill.current_version_id)
    assert current is not None
    version_id = uuid4()
    db_session.add(
        PluginVersion(
            id=version_id,
            plugin_id=skill.id,
            version_number=2,
            bundle_file_id=current.bundle_file_id,
            bundle_sha256=current.bundle_sha256,
        )
    )
    db_session.flush()
    db_session.add(
        PluginSkill(
            plugin_version_id=version_id,
            path="",
            frontmatter={"name": f"{skill.name}-draft", "description": "Draft"},
        )
    )
    db_session.execute(
        update(Plugin)
        .where(Plugin.id == skill.id)
        .values(current_version_id=version_id)
    )
    db_session.flush()
    return version_id


def test_version_each_kind_of_user_runs(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    """The owner, editors and share recipients run the newest version. A user
    who gets the plugin only through the organization runs the published one,
    also when a group row with no permission gives a setting. A user with both
    runs the newest. Skill names come from the version each user runs."""
    owner = make_user(db_session, standard_account=True)
    editor = make_user(db_session, standard_account=True)
    viewer = make_user(db_session, standard_account=True)
    group = make_group(db_session)
    group_member = _member_of(db_session, group)
    setting_group = make_group(db_session)
    setting_member = _member_of(db_session, setting_group)
    org_only = make_user(db_session, standard_account=True)
    skill = make_skill(db_session, author_user_id=owner.id)
    share_plugin_with_user(db_session, skill.id, editor.id, SkillSharePermission.EDITOR)
    share_plugin_with_user(db_session, skill.id, viewer.id, SkillSharePermission.VIEWER)
    share_plugin_with_group(
        db_session, skill.id, group.id, SkillSharePermission.VIEWER, None
    )
    share_plugin_with_group(db_session, skill.id, setting_group.id, None, DEFAULT)
    set_skill_public_permission(
        skill=skill,
        public_permission=SkillSharePermission.VIEWER,
        db_session=db_session,
    )
    plugin = db_session.get(Plugin, skill.id)
    assert plugin is not None and plugin.published_version_id is not None
    published_id = plugin.published_version_id
    draft_id = _add_draft_version(db_session, skill)
    users = [owner, editor, viewer, group_member, setting_member, org_only]

    states = _states(db_session, users, [skill])
    newest = {owner.id, editor.id, viewer.id, group_member.id}
    for user in users:
        state = states[(user.id, skill.id)]
        expected = draft_id if user.id in newest else published_id
        assert state.version_id == expected, user.email
        # The skills come from the version the user runs.
        assert state.skill_names == (
            (f"{skill.name}-draft",) if user.id in newest else (skill.name,)
        ), user.email
        assert (state.marketplace_kind, state.marketplace_name) == (
            MarketplaceKind.ORGANIZATION_LIBRARY,
            "Organization library",
        )
    assert states[(setting_member.id, skill.id)].installation_policy == DEFAULT
    assert states[(setting_member.id, skill.id)].enabled

    # An empty published pointer means the newest version.
    db_session.execute(
        update(Plugin).where(Plugin.id == skill.id).values(published_version_id=None)
    )
    state = _states(db_session, [org_only], [skill])[(org_only.id, skill.id)]
    assert state.version_id == draft_id


def test_a_name_clash_after_the_source_prefix_keeps_the_company_copy(
    db_session: Session,
    test_user: User,  # noqa: ARG001
) -> None:
    """A company and a personal marketplace with one name give their
    same-name skills one prefixed name: the company copy loads and the
    personal copy shows Not loaded. After the user turns off the company copy,
    the personal copy loads."""
    user = make_user(db_session, standard_account=True)
    name = f"clash-{uuid4().hex[:8]}"
    marketplace_name = f"acme-{uuid4().hex[:8]}"
    company_marketplace = Marketplace(
        id=uuid4(),
        kind=MarketplaceKind.GITHUB,
        name=marketplace_name,
        repository=f"acme/{marketplace_name}",
    )
    personal_marketplace = Marketplace(
        id=uuid4(),
        kind=MarketplaceKind.GITHUB,
        name=marketplace_name,
        repository=f"acme/{marketplace_name}-copy",
        owner_user_id=user.id,
    )
    db_session.add_all([company_marketplace, personal_marketplace])
    db_session.flush()
    company = make_skill(
        db_session, name=name, is_public=True, marketplace_id=company_marketplace.id
    )
    personal = make_skill(
        db_session,
        name=name,
        author_user_id=user.id,
        marketplace_id=personal_marketplace.id,
    )
    own = make_skill(db_session, name=name, author_user_id=user.id)
    # The personal copy is older, but the company copy comes first.
    set_plugin_created_at(db_session, personal.id, datetime(2025, 1, 1, tzinfo=UTC))
    set_plugin_preferences__no_commit(
        user.id, [company.id, personal.id, own.id], True, db_session
    )
    for skill in (company, personal, own):
        set_current_version_validity(db_session, skill.id, True)

    def names() -> dict[UUID, list[str]]:
        db_session.expire_all()
        return {
            runtime.id: [folder.name for folder in runtime.folders]
            for runtime in list_runtime_skills_for_user(
                user=user, db_session=db_session
            )
            if runtime.name == name
        }

    assert names() == {
        company.id: [f"{marketplace_name}:{name}"],
        own.id: [f"uploads:{name}"],
    }
    states = skill_user_states(user, [company.id, personal.id, own.id], db_session)
    assert states[personal.id].enabled
    assert states[personal.id].name_in_use == SkillNameInUse(
        name=f"{marketplace_name}:{name}",
        used_by_plugin=name,
        used_by_source=marketplace_name,
    )
    assert states[company.id].name_in_use is None

    set_plugin_preferences__no_commit(user.id, [company.id], False, db_session)
    assert names() == {
        personal.id: [f"{marketplace_name}:{name}"],
        own.id: [f"uploads:{name}"],
    }
    states = skill_user_states(user, [personal.id], db_session)
    assert states[personal.id].name_in_use is None


def _bundle(name: str) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        bundle_zip.writestr("SKILL.md", f"---\nname: {name}\ndescription: d\n---\n")
    return output.getvalue()


def test_two_skills_with_one_name_load_in_their_own_folders(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    test_user: User,  # noqa: ARG001
) -> None:
    """Each skill goes in its own folder, and its SKILL.md frontmatter name is
    its name."""
    user = make_user(db_session, standard_account=True)
    owner = make_user(db_session, standard_account=True)
    name = f"push-name-{uuid4().hex[:8]}"
    published = make_skill(db_session, name=name, is_public=True)
    shared = make_skill(db_session, name=name, author_user_id=owner.id)
    share_plugin_with_user(db_session, shared.id, user.id, SkillSharePermission.VIEWER)
    set_plugin_preferences__no_commit(
        user.id, [published.id, shared.id], True, db_session
    )
    for skill in (published, shared):
        set_current_version_validity(db_session, skill.id, True)
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.side_effect = lambda *_args, **_kwargs: io.BytesIO(
        _bundle(name)
    )
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)

    files = _chat_vm_files(user, db_session)

    handle = owner.email.split("@")[0].replace("_", "-")
    for source in ("organization-library", handle):
        frontmatter, _ = parse_skill_md_frontmatter(files[f"{source}--{name}/SKILL.md"])
        assert frontmatter["name"] == f"{source}:{name}"
    assert f"{name}/SKILL.md" not in files
    read_ids = {call.args[0] for call in file_store.read_file.call_args_list}
    assert {
        _current_bundle_file_id(db_session, published),
        _current_bundle_file_id(db_session, shared),
    } <= read_ids


def test_a_skill_that_fails_validation_leaves_its_name_to_the_valid_one(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    test_user: User,  # noqa: ARG001
) -> None:
    """Names go only to skills that load: an unvalidated skill with an invalid
    bundle neither takes a source prefix nor keeps the name from the valid
    skill with the same name."""
    user = make_user(db_session, standard_account=True)
    owner = make_user(db_session, standard_account=True)
    name = f"lazy-name-{uuid4().hex[:8]}"
    published = make_skill(db_session, name=name, is_public=True)
    shared = make_skill(db_session, name=name, author_user_id=owner.id)
    share_plugin_with_user(db_session, shared.id, user.id, SkillSharePermission.VIEWER)
    set_plugin_preferences__no_commit(
        user.id, [published.id, shared.id], True, db_session
    )
    set_current_version_validity(db_session, published.id, None)
    set_current_version_validity(db_session, shared.id, True)
    invalid_file_id = _current_bundle_file_id(db_session, published)
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.side_effect = lambda file_id, **_kwargs: io.BytesIO(
        b"not a zip" if file_id == invalid_file_id else _bundle(name)
    )
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)
    monkeypatch.setattr(skill_module, "get_default_file_store", lambda: file_store)
    persisted: list[SkillValidityUpdate] = []
    monkeypatch.setattr(skill_module, "persist_skill_validity", persisted.extend)

    files = _chat_vm_files(user, db_session)

    frontmatter, _ = parse_skill_md_frontmatter(files[f"{name}/SKILL.md"])
    assert frontmatter["name"] == name
    assert not any(path.startswith("organization-library--") for path in files)
    assert persisted == [
        SkillValidityUpdate(
            skill_id=published.id, bundle_file_id=invalid_file_id, is_valid=False
        )
    ]


def test_a_loaded_chat_skill_uses_the_folder_its_files_are_under(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    test_user: User,  # noqa: ARG001
) -> None:
    """Chat lists names before the unvalidated skill fails validation, so the
    valid skill's listed folder is prefixed. Its files come back under the
    folder that the run-time naming gives it, and the result names that
    folder."""
    user = make_user(db_session, standard_account=True)
    owner = make_user(db_session, standard_account=True)
    name = f"lazy-folder-{uuid4().hex[:8]}"
    published = make_skill(db_session, name=name, is_public=True)
    shared = make_skill(db_session, name=name, author_user_id=owner.id)
    share_plugin_with_user(db_session, shared.id, user.id, SkillSharePermission.VIEWER)
    set_plugin_preferences__no_commit(
        user.id, [published.id, shared.id], True, db_session
    )
    set_current_version_validity(db_session, published.id, None)
    set_current_version_validity(db_session, shared.id, True)
    invalid_file_id = _current_bundle_file_id(db_session, published)
    file_store = MagicMock(spec=FileStore)
    file_store.read_file.side_effect = lambda file_id, **_kwargs: io.BytesIO(
        b"not a zip" if file_id == invalid_file_id else _bundle(name)
    )
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)
    monkeypatch.setattr(skill_module, "get_default_file_store", lambda: file_store)
    monkeypatch.setattr(skill_module, "persist_skill_validity", lambda _updates: None)
    listed = next(
        skill
        for skill in list_chat_skills(db_session, user, with_sandbox=False)
        if skill.plugin_id == shared.id
    )
    assert listed.folder != name

    files = skill_files.build_chat_skill_files(listed, user, db_session)

    assert files is not None
    assert files.folder == name
    assert f"{name}/SKILL.md" in files.files
    assert all(path.startswith(f"{files.folder}/") for path in files.files)


@pytest.mark.parametrize(
    ("read_fails", "persist_fails"),
    [(False, False), (True, False), (False, True)],
    ids=["valid", "read-failure", "persist-failure"],
)
def test_an_unvalidated_skill_is_validated_before_it_loads(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    test_user: User,  # noqa: ARG001
    read_fails: bool,
    persist_fails: bool,
) -> None:
    """A valid bundle loads and is recorded as valid, also when the record
    fails. A bundle that cannot be read stays unclassified and does not load."""
    user = make_user(db_session, standard_account=True)
    name = f"unvalidated-{uuid4().hex[:8]}"
    skill = make_skill(db_session, name=name, author_user_id=user.id)
    set_plugin_preferences__no_commit(user.id, [skill.id], True, db_session)
    set_current_version_validity(db_session, skill.id, None)
    file_store = MagicMock(spec=FileStore)
    if read_fails:
        file_store.read_file.side_effect = TimeoutError("temporary outage")
    else:
        file_store.read_file.side_effect = lambda *_args, **_kwargs: io.BytesIO(
            _bundle(name)
        )
    monkeypatch.setattr(skill_files, "get_default_file_store", lambda: file_store)
    monkeypatch.setattr(skill_module, "get_default_file_store", lambda: file_store)
    persisted: list[SkillValidityUpdate] = []

    def persist(updates: list[SkillValidityUpdate]) -> None:
        if persist_fails:
            raise RuntimeError("database unavailable")
        persisted.extend(updates)

    monkeypatch.setattr(skill_module, "persist_skill_validity", persist)

    files = _chat_vm_files(user, db_session)

    assert (f"{name}/SKILL.md" in files) is not read_fails
    expected = (
        []
        if read_fails or persist_fails
        else [
            SkillValidityUpdate(
                skill_id=skill.id,
                bundle_file_id=_current_bundle_file_id(db_session, skill),
                is_valid=True,
            )
        ]
    )
    assert persisted == expected


def _chat_vm_files(user: User, db_session: Session) -> dict[str, bytes]:
    """The files of every skill the user runs, as the chat VM gets them."""
    return skill_files._assemble_skills(
        list_runtime_skills_for_user(db_session=db_session, user=user),
        CHAT_SKILLS_PATH,
    ).files


# The enabled value of each setting for each choice ("none": no choice).
_ENABLED_BY_CHOICE = {
    REQUIRED: {"on": True, "off": True, "none": True},
    DEFAULT: {"on": True, "off": False, "none": True},
    AVAILABLE: {"on": True, "off": False, "none": False},
}


@pytest.mark.parametrize("path", ["owner", "user share", "group share", "company"])
@pytest.mark.parametrize("choice", ["on", "off", "none"])
@pytest.mark.parametrize("setting", [REQUIRED, DEFAULT, AVAILABLE, NOT_AVAILABLE])
def test_each_row_of_the_truth_table(
    db_session: Session,
    test_user: User,  # noqa: ARG001
    setting: PluginInstallationPolicy,
    choice: str,
    path: str,
) -> None:
    """The owner and a share get at least Available. The company path needs a
    published plugin, and hides a Not available one."""
    owner = make_user(db_session, standard_account=True)
    member = make_user(db_session, standard_account=True)
    skill = make_skill(db_session, author_user_id=owner.id, is_public=path == "company")
    _set_company_setting(db_session, skill, setting)
    user = owner if path == "owner" else member
    if path == "user share":
        share_plugin_with_user(
            db_session, skill.id, member.id, SkillSharePermission.VIEWER
        )
    elif path == "group share":
        group = make_group(db_session)
        add_user_to_group(db_session, member, group)
        share_plugin_with_group(
            db_session, skill.id, group.id, SkillSharePermission.VIEWER
        )
    if choice != "none":
        set_plugin_preferences__no_commit(
            user.id, [skill.id], choice == "on", db_session
        )
    db_session.flush()

    state = _states(db_session, [user], [skill]).get((user.id, skill.id))

    if setting == NOT_AVAILABLE and path == "company":
        assert state is None
        return
    expected = AVAILABLE if setting == NOT_AVAILABLE else setting
    assert state is not None
    assert (state.installation_policy, state.enabled) == (
        expected,
        _ENABLED_BY_CHOICE[expected][choice],
    )
