"""Chat gets each user's custom skills at the version the user runs, and no
built-in, external-app or invalid skills."""

import io
import zipfile
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import UploadFile
from sqlalchemy.orm import Session

from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import (
    IntegrationAuthMethod,
    IntegrationAuthMode,
    PluginInstallationPolicy,
    SkillSharePermission,
)
from onyx.db.models import Plugin, User
from onyx.db.plugin import (
    get_stored_version_content,
    get_visible_versions_skill_md,
    set_plugin_preferences__no_commit,
)
from onyx.db.skill import (
    SkillSharingChange,
    create_custom_skill__no_commit,
    list_chat_skills,
    list_runtime_skills_for_user,
    replace_skill_bundle,
    set_skill_enabled_for_user,
    set_skill_installation_policy,
    transfer_private_plugins__no_commit,
)
from onyx.db.users import delete_user_from_db__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.server.features.sandbox.models import CHAT_SKILLS_PATH
from onyx.server.features.skill.api import (
    preview_skill_for_current_user,
    read_skill_file_for_current_user,
    replace_current_user_skill_bundle,
)
from onyx.server.features.skill.response_helpers import skill_response_for_user
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    CHAT_BUILT_IN_SKILL_IDS,
    DEEP_RESEARCH_SKILL_ID,
    PLUGIN_MANAGEMENT_SKILL_ID,
    BuiltInSkillDefinition,
)
from onyx.skills.content import read_chat_skills_md, read_versions_skill_md
from onyx.skills.ingest import delete_bundle_blob, ingest_skill_bundle
from onyx.skills.models import ChatSkill, ChatSkillFiles
from onyx.skills.skill_files import build_chat_skill_files
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.craft.db_helpers import (
    add_user_to_group,
    make_chat_custom_skill,
    make_group,
    make_skill,
    make_user,
    set_current_version_validity,
    share_plugin_with_group,
    share_plugin_with_user,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    make_app_integration,
)


def _bundle(name: str, version: str, short_description: str | None = None) -> bytes:
    metadata = (
        f"metadata:\n  short-description: {short_description}\n"
        if short_description
        else ""
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        bundle_zip.writestr(
            "SKILL.md",
            f"---\nname: {name}\ndescription: Skill {version}\n{metadata}---\n\n"
            f"Instructions {version}\n",
        )
    return output.getvalue()


@pytest.fixture
def bundle_ids() -> Iterator[list[str]]:
    ids: list[str] = []
    yield ids
    file_store = get_default_file_store()
    for bundle_file_id in ids:
        delete_bundle_blob(file_store, bundle_file_id)


@pytest.fixture(scope="module")
def created_user_ids() -> Iterator[list[UUID]]:
    """Users the module made. They go after the last test, once the skill
    table restore has removed the plugins that their marketplaces hold."""
    ids: list[UUID] = []
    yield ids
    with get_session_with_tenant(
        tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
    ) as session:
        for user_id in ids:
            user = session.get(User, user_id)
            if user is not None:
                delete_user_from_db__no_commit(user, session)
        session.commit()


@pytest.fixture
def users(db_session: Session, created_user_ids: list[UUID]) -> tuple[User, User]:
    author = make_user(db_session, standard_account=True)
    org_only = make_user(db_session, standard_account=True)
    created_user_ids.extend([author.id, org_only.id])
    return author, org_only


def test_chat_skills_use_the_version_each_user_runs(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    bundle_ids: list[str],
    users: tuple[User, User],
) -> None:
    author, org_only = users
    name = f"chat-{author.id.hex[:8]}"
    file_store = get_default_file_store()
    first = ingest_skill_bundle(
        _bundle(name, "one"), f"{name}.zip", file_store, expected_name=name
    )
    bundle_ids.append(first.bundle_file_id)
    skill = create_custom_skill__no_commit(
        first,
        author,
        db_session,
        change=SkillSharingChange(
            public_permission=SkillSharePermission.VIEWER,
            set_public_permission=True,
        ),
    )
    set_skill_installation_policy(skill, PluginInstallationPolicy.DEFAULT, db_session)
    plugin = db_session.get(Plugin, skill.id)
    assert plugin is not None
    first_version_id: UUID = plugin.current_version_id
    second = ingest_skill_bundle(
        _bundle(name, "two", short_description="Short two"),
        f"{name}.zip",
        file_store,
        expected_name=name,
    )
    bundle_ids.append(second.bundle_file_id)
    replace_skill_bundle(
        skill=skill,
        ingested=second,
        base_version_id=None,
        user=author,
        skip_if_unchanged=False,
        db_session=db_session,
    )
    plugin.published_version_id = first_version_id
    db_session.commit()

    author_skills = {
        skill.name: skill
        for skill in list_chat_skills(db_session, author, with_sandbox=False)
    }
    org_skills = {
        skill.name: skill
        for skill in list_chat_skills(db_session, org_only, with_sandbox=False)
    }

    # Each user's version is its own copy key, so a new version replaces it.
    author_files = build_chat_skill_files(author_skills[name], author, db_session)
    org_files = build_chat_skill_files(org_skills[name], org_only, db_session)
    assert author_files is not None and org_files is not None
    assert author_files.version != org_files.version

    assert (
        author_skills[name].description,
        author_skills[name].short_description,
    ) == ("Skill two", "Short two")
    assert (
        org_skills[name].description,
        org_skills[name].short_description,
    ) == ("Skill one", None)
    skill_md = read_versions_skill_md(
        [(author_skills[name].version_id, ""), (org_skills[name].version_id, "")],
        author.id,
        db_session,
    )
    for version_id, version in (
        (author_skills[name].version_id, "two"),
        (org_skills[name].version_id, "one"),
    ):
        text = skill_md[(version_id, "")]
        assert text.startswith(f"---\nname: {name}\n")
        assert f"description: Skill {version}" in text
        assert text.rstrip().endswith(f"Instructions {version}")
    built_in_names = {
        runtime.name
        for runtime in list_runtime_skills_for_user(db_session=db_session, user=author)
        if runtime.built_in_skill_id is not None
    }
    assert built_in_names
    assert not built_in_names & set(author_skills)


def test_chat_skills_keep_app_skills_and_leave_out_invalid_skills(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User],
) -> None:
    user, _ = users
    # The app's plugin holds the skill; the user has not connected the app.
    app_skill = make_skill(db_session, is_public=True)
    integration, _ = make_app_integration(
        db_session,
        name=app_skill.name,
        auth_mode=IntegrationAuthMode.INDIVIDUAL,
        auth_method=IntegrationAuthMethod.API_KEY,
        header_template={"Authorization": "Bearer {token}"},
    )
    try:
        invalid_skill = make_skill(db_session, is_public=True)
        valid_skill = make_skill(db_session, is_public=True)
        for skill in (app_skill, invalid_skill, valid_skill):
            set_skill_enabled_for_user(
                skill_id=skill.id, enabled=True, user=user, db_session=db_session
            )
        set_current_version_validity(db_session, invalid_skill.id, False)

        runtime_names = {
            runtime.name
            for runtime in list_runtime_skills_for_user(
                db_session=db_session, user=user
            )
        }
        chat_names = {
            skill.name
            for skill in list_chat_skills(db_session, user, with_sandbox=False)
        }

        assert {app_skill.name, valid_skill.name} <= runtime_names
        assert invalid_skill.name not in runtime_names
        assert {app_skill.name, valid_skill.name} <= chat_names
        assert invalid_skill.name not in chat_names
    finally:
        delete_integrations(db_session, [integration.id])


def test_chat_skills_follow_install_settings_and_their_names(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User],
) -> None:
    """Chat gets the custom skills the sandbox loads: a group's Not available
    hides a skill and its SKILL.md, Required turns a skill on, and
    standalone skills with one name all load with their source in front: a
    share from another user's uploads has the sharer's handle."""
    user, other = users
    group = make_group(db_session)
    add_user_to_group(db_session, user, group)
    hidden = make_skill(db_session, is_public=True)
    required = make_skill(db_session, is_public=True)
    name = f"chat-order-{uuid4().hex[:8]}"
    published = make_skill(db_session, name=name, is_public=True)
    own = make_skill(db_session, name=name, author_user_id=user.id)
    shared = make_skill(db_session, name=name, author_user_id=other.id)
    share_plugin_with_user(db_session, shared.id, user.id, SkillSharePermission.VIEWER)
    for skill in (hidden, required, published, own, shared):
        set_current_version_validity(db_session, skill.id, True)
    for skill, policy in (
        (hidden, PluginInstallationPolicy.DEFAULT),
        (published, PluginInstallationPolicy.DEFAULT),
        (required, None),
    ):
        set_skill_installation_policy(skill, policy, db_session)
    share_plugin_with_group(
        db_session, hidden.id, group.id, None, PluginInstallationPolicy.NOT_AVAILABLE
    )
    share_plugin_with_group(
        db_session, required.id, group.id, None, PluginInstallationPolicy.REQUIRED
    )
    set_plugin_preferences__no_commit(user.id, [own.id, shared.id], True, db_session)
    db_session.commit()

    chat = {
        skill.name: skill
        for skill in list_chat_skills(db_session, user, with_sandbox=False)
    }
    runtime = {
        runtime.version.id
        for runtime in list_runtime_skills_for_user(db_session=db_session, user=user)
        if runtime.version is not None
    }

    assert hidden.name not in chat
    assert required.name in chat
    assert hidden.name in {
        skill.name for skill in list_chat_skills(db_session, other, with_sandbox=False)
    }
    assert required.name not in {
        skill.name for skill in list_chat_skills(db_session, other, with_sandbox=False)
    }
    assert name not in chat
    library_name = f"organization-library:{name}"
    own_name = f"uploads:{name}"
    assert (chat[library_name].source, chat[own_name].source) == (
        "Organization library",
        "My uploads",
    )
    assert chat[own_name].folder == f"uploads--{name}"
    shared_name = f"{other.email.split('@')[0].replace('_', '-')}:{name}"
    assert chat[shared_name].source == other.email
    assert {
        skill.version_id for skill in chat.values() if skill.built_in_skill_id is None
    } == runtime
    published_plugin = db_session.get(Plugin, published.id)
    hidden_plugin = db_session.get(Plugin, hidden.id)
    assert published_plugin is not None and hidden_plugin is not None
    assert chat[library_name].version_id == published_plugin.current_version_id
    # A picked skill's SKILL.md is read only for a skill the user can see.
    assert not get_visible_versions_skill_md(
        [(hidden_plugin.current_version_id, "")], user.id, db_session
    )
    assert get_visible_versions_skill_md(
        [(hidden_plugin.current_version_id, "")], other.id, db_session
    )


def test_chat_built_ins_need_the_sandbox_and_name_their_vm_folder(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User],
) -> None:
    """Built-ins are in the ``onyx`` namespace, so a custom skill can have a
    built-in's name and keep it."""
    user, _ = users
    custom_pptx = make_skill(db_session, name="pptx", author_user_id=user.id)
    set_current_version_validity(db_session, custom_pptx.id, True)
    set_plugin_preferences__no_commit(user.id, [custom_pptx.id], True, db_session)
    # Without the sandbox tools, only the built-ins that need none.
    assert {
        skill.built_in_skill_id
        for skill in list_chat_skills(db_session, user, with_sandbox=False)
        if skill.built_in_skill_id
    } == {DEEP_RESEARCH_SKILL_ID, PLUGIN_MANAGEMENT_SKILL_ID}

    skills = {
        skill.name: skill
        for skill in list_chat_skills(db_session, user, with_sandbox=True)
    }
    built_ins = {
        name: skill
        for name, skill in skills.items()
        if skill.built_in_skill_id is not None
    }
    assert "onyx:pptx" in built_ins
    assert {skill.built_in_skill_id for skill in built_ins.values()} <= (
        CHAT_BUILT_IN_SKILL_IDS
    )
    assert skills["pptx"].plugin_id == custom_pptx.id

    pptx = built_ins["onyx:pptx"]
    assert pptx.folder == "onyx--pptx"
    skill_md = read_chat_skills_md([pptx], user.id, db_session, with_sandbox=True)[
        (pptx.version_id, pptx.path)
    ]
    assert skill_md.startswith(f"Skill files: {CHAT_SKILLS_PATH}/onyx--pptx/")
    assert f"python {CHAT_SKILLS_PATH}/onyx--pptx/scripts/lint.py" in skill_md
    vm_files = build_chat_skill_files(pptx, user, db_session)
    assert vm_files is not None
    assert (
        f"python {CHAT_SKILLS_PATH}/onyx--pptx/scripts/lint.py".encode()
        in vm_files.files["onyx--pptx/SKILL.md"]
    )
    assert (
        f"python {CHAT_SKILLS_PATH}/onyx--pptx/scripts/thumbnail.py".encode()
        in vm_files.files["onyx--pptx/editing.md"]
    )


def test_a_built_in_skill_page_lists_and_reads_the_files_its_vm_folder_gets(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User],
) -> None:
    user, _ = users
    row = BUILT_IN_SKILLS["pptx"]
    pptx = next(
        skill
        for skill in list_chat_skills(db_session, user, with_sandbox=True)
        if skill.built_in_skill_id == "pptx"
    )
    vm_paths = {
        path.removeprefix("onyx--pptx/")
        for path in _files(build_chat_skill_files(pptx, user, db_session))
    }

    preview = preview_skill_for_current_user(row.id, user=user, db_session=db_session)
    listed = {file.path for file in preview.files}
    charts = read_skill_file_for_current_user(row.id, "charts.md", user)

    assert {"charts.md", "scripts/lint.py"} <= listed
    assert listed == vm_paths - {"SKILL.md"}
    assert charts.text == (BUILT_IN_SKILLS["pptx"].source_dir / "charts.md").read_text(
        encoding="utf-8"
    )
    for folder in ("skills/plan", "../slack", "/etc"):
        with pytest.raises(OnyxError) as error:
            preview_skill_for_current_user(
                row.id, folder, user=user, db_session=db_session
            )
        assert error.value.error_code == OnyxErrorCode.NOT_FOUND
    for path in ("missing.md", "../slack/SKILL.md"):
        with pytest.raises(OnyxError) as error:
            read_skill_file_for_current_user(row.id, path, user)
        assert error.value.error_code == OnyxErrorCode.NOT_FOUND


def test_a_built_in_plugin_skill_page_lists_and_reads_its_files(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, _ = users
    folder = tmp_path / "kit" / "skills" / "plan"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: plan\ndescription: Plan.\n---\nWrite the plan.\n"
    )
    (folder / "notes.md").write_text("plan notes")
    monkeypatch.setattr("onyx.skills.built_in.BUILTIN_SKILLS_PATH", tmp_path)
    row = BuiltInSkillDefinition(built_in_skill_id="kit")
    monkeypatch.setitem(BUILT_IN_SKILLS, "kit", row)

    preview = preview_skill_for_current_user(
        row.id, "skills/plan", user=user, db_session=db_session
    )
    notes = read_skill_file_for_current_user(row.id, "skills/plan/notes.md", user)

    assert preview.instructions_markdown.strip() == "Write the plan."
    assert [file.path for file in preview.files] == ["notes.md"]
    assert notes.text == "plan notes"
    assert (
        preview_skill_for_current_user(row.id, user=user, db_session=db_session)
        == preview
    )
    with pytest.raises(OnyxError) as error:
        preview_skill_for_current_user(
            row.id, "skills/other", user=user, db_session=db_session
        )
    assert error.value.error_code == OnyxErrorCode.NOT_FOUND


def _bundle_upload(files: dict[str, str]) -> UploadFile:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        for path, content in files.items():
            bundle_zip.writestr(path, content)
    return UploadFile(file=io.BytesIO(output.getvalue()), filename="bundle.zip")


def _files(skill_files: ChatSkillFiles | None) -> dict[str, bytes]:
    assert skill_files is not None
    return skill_files.files


def _custom_chat_skill(
    db_session: Session, bundle_ids: list[str], author: User, files: dict[str, str]
) -> ChatSkill:
    skill, _, bundle_id = make_chat_custom_skill(db_session, author, files)
    bundle_ids.append(bundle_id)
    return skill


def test_a_custom_chat_skill_copies_its_folder_and_names_it(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    bundle_ids: list[str],
    users: tuple[User, User],
) -> None:
    author, _ = users
    name = f"copy-{author.id.hex[:8]}"
    skill = _custom_chat_skill(
        db_session,
        bundle_ids,
        author,
        {
            "SKILL.md": f"---\nname: {name}\ndescription: Copy\n---\n\n"
            "Run python ${CLAUDE_SKILL_DIR}/scripts/run.py.\n",
            "scripts/run.py": "print(1)\n",
        },
    )

    files = _files(build_chat_skill_files(skill, author, db_session))
    folder = f"{CHAT_SKILLS_PATH}/{name}"
    assert sorted(files) == [f"{name}/SKILL.md", f"{name}/scripts/run.py"]
    copied_md = files[f"{name}/SKILL.md"].decode()

    key = (skill.version_id, skill.path)
    with_sandbox = read_chat_skills_md(
        [skill], author.id, db_session, with_sandbox=True
    )
    assert with_sandbox[key].startswith(f"Skill files: {folder}/ (read-only). ")
    assert f"Run python {folder}/scripts/run.py." in with_sandbox[key]
    assert f"Run python {folder}/scripts/run.py." in copied_md
    without = read_chat_skills_md([skill], author.id, db_session, with_sandbox=False)
    assert without[key].startswith(f"---\nname: {name}\n")

    # A skill with only SKILL.md has nothing to load.
    only_md = _custom_chat_skill(
        db_session,
        bundle_ids,
        author,
        {"SKILL.md": f"---\nname: only-{name}\ndescription: Only\n---\n\nHi.\n"},
    )
    text = read_chat_skills_md([only_md], author.id, db_session, with_sandbox=True)
    assert text[(only_md.version_id, only_md.path)].startswith("---\nname: only-")


def test_a_renamed_skill_takes_its_plugin_name_everywhere(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    bundle_ids: list[str],
    users: tuple[User, User],
) -> None:
    leaver, heir = users
    name = f"zeta-{leaver.id.hex[:8]}"
    files = {"SKILL.md": f"---\nname: {name}\ndescription: Zeta\n---\n\nHi.\n"}
    _, moved, moved_bundle = make_chat_custom_skill(db_session, leaver, files)
    _, kept, kept_bundle = make_chat_custom_skill(db_session, heir, files)
    bundle_ids.extend([moved_bundle, kept_bundle])

    transfer = transfer_private_plugins__no_commit(
        user_id=leaver.id, new_owner_user_id=heir.id, db_session=db_session
    )
    db_session.commit()
    renamed = f"{name}-2"
    assert [(r.plugin_id, r.new_name) for r in transfer.renames] == [
        (moved.id, renamed)
    ]

    response = skill_response_for_user(moved, heir, db_session)
    assert response.name == renamed
    assert skill_response_for_user(kept, heir, db_session).name == name
    runtime_names = {
        runtime.name
        for runtime in list_runtime_skills_for_user(db_session=db_session, user=heir)
    }
    assert {name, renamed} <= runtime_names

    chat_skills = {
        skill.name: skill
        for skill in list_chat_skills(db_session, heir, with_sandbox=True)
    }
    assert chat_skills[renamed].version_id == moved.current_version_id
    skill_md = read_chat_skills_md(
        [chat_skills[renamed]], heir.id, db_session, with_sandbox=False
    )
    assert skill_md[(moved.current_version_id, "")].startswith(
        f"---\nname: {renamed}\n"
    )
    chat_files = _files(build_chat_skill_files(chat_skills[renamed], heir, db_session))
    assert (
        chat_files[f"{renamed}/SKILL.md"].decode().startswith(f"---\nname: {renamed}\n")
    )

    # A replacement bundle may use the new name or the former one.
    for bundle_name in (renamed, name):
        replace_current_user_skill_bundle(
            plugin_id=moved.id,
            bundle=_bundle_upload(
                {"SKILL.md": f"---\nname: {bundle_name}\ndescription: Z\n---\n\nHi.\n"}
            ),
            base_version_id=None,
            user=heir,
            db_session=db_session,
        )
        db_session.refresh(moved)
        stored = get_stored_version_content(moved.current_version_id, db_session)
        assert stored.bundle_file_id is not None
        bundle_ids.append(stored.bundle_file_id)
        assert stored.name == name
        assert skill_response_for_user(moved, heir, db_session).name == renamed
