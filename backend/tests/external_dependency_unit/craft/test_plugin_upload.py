import contextvars
import io
import json
import threading
import zipfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi import UploadFile
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import (
    GrantSource,
    Permission,
    PluginInstallationPolicy,
    SkillSharePermission,
)
from onyx.db.models import (
    Integration__User,
    Integration__UserGroup,
    PermissionGrant,
    Plugin,
    Plugin__UserGroup,
    PluginSkill,
    PluginVersion,
    User,
    User__UserGroup,
    UserGroup,
    UserIntegrationPreference,
)
from onyx.db.plugin import (
    PluginAccessChange,
    PluginUserGrant,
    apply_plugin_access_change__no_commit,
)
from onyx.db.skill import (
    list_chat_skills,
    list_runtime_skills_for_user,
    publish_skill__no_commit,
)
from onyx.db.users import delete_user_from_db__no_commit
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.integrations import plugin_needs
from onyx.integrations.integration_catalog import CATALOG
from onyx.integrations.models import PluginNeedState
from onyx.integrations.service import list_member_integrations
from onyx.llm.model_capabilities import ToolFamily
from onyx.server.features.integrations.models import MemberIntegration
from onyx.server.features.skill import api
from onyx.server.features.skill.models import (
    SkillBulkActionRequest,
    SkillEnableRequest,
    SkillVersionRestoreRequest,
)
from onyx.server.features.skill.response_helpers import skill_response_for_user
from onyx.skills.ingest import delete_bundle_blob
from onyx.skills.plugin_bundle import NO_SKILL_OR_MCP_SERVER
from onyx.skills.skill_files import build_chat_skill_files
from onyx.tools.tool_implementations.skills.skill_tools import (
    SKILL_READ_SHAPES,
    SkillsListTool,
    skills_catalog,
)
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
from tests.external_dependency_unit.craft.db_helpers import (
    add_user_to_group,
    make_group,
    make_user,
)
from tests.external_dependency_unit.integration_helpers import (
    delete_integrations,
    give_access,
    make_mcp_integration,
)

MCP_URL = "https://mcp.plugin-upload.test/mcp"


def _skill_md(name: str) -> str:
    return f"---\nname: {name}\ndescription: The {name} skill.\n---\n\nSteps.\n"


def _plugin_zip(
    name: str,
    skills: list[str],
    *,
    commands: tuple[str, ...] = (),
    servers: dict[str, object] | None = None,
    version: str = "1.0.0",
    description: str = "Kit.",
) -> UploadFile:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        bundle_zip.writestr(
            f"{name}/.claude-plugin/plugin.json",
            json.dumps({"name": name, "version": version, "description": description}),
        )
        for skill in skills:
            bundle_zip.writestr(f"{name}/skills/{skill}/SKILL.md", _skill_md(skill))
            bundle_zip.writestr(f"{name}/skills/{skill}/notes.md", f"{skill} notes")
        for command in commands:
            bundle_zip.writestr(f"{name}/commands/{command}.md", f"Run {command}.")
        if servers is not None:
            bundle_zip.writestr(
                f"{name}/.mcp.json", json.dumps({"mcpServers": servers})
            )
    return UploadFile(file=io.BytesIO(output.getvalue()), filename=f"{name}.zip")


def _http(url: str = MCP_URL) -> dict[str, str]:
    return {"type": "http", "url": url}


@pytest.fixture(scope="module")
def created_user_ids() -> Iterator[list[UUID]]:
    """Users go after the last test, once the skill table restore removed the
    plugins of their "My uploads"."""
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
def users(db_session: Session, created_user_ids: list[UUID]) -> tuple[User, User, User]:
    made = tuple(make_user(db_session, standard_account=True) for _ in range(3))
    db_session.commit()
    created_user_ids.extend(user.id for user in made)
    return made[0], made[1], made[2]


@pytest.fixture
def integration_ids(db_session: Session) -> Iterator[list[int]]:
    ids: list[int] = []
    yield ids
    delete_integrations(db_session, ids)


@pytest.fixture(autouse=True)
def bundle_cleanup(
    db_session: Session,
    users: tuple[User, User, User],  # noqa: ARG001
    created_user_ids: list[UUID],
) -> Iterator[None]:
    yield
    db_session.rollback()
    file_store = get_default_file_store()
    for file_id in db_session.scalars(
        select(PluginVersion.bundle_file_id).where(
            PluginVersion.created_by_user_id.in_(created_user_ids)
        )
    ):
        if file_id is not None:
            delete_bundle_blob(file_store, file_id)


def _save(
    user: User,
    upload: UploadFile,
    db_session: Session,
    *,
    save_as_new: bool = False,
    plugin_id: UUID | None = None,
    name: str | None = None,
) -> api.PluginUploadResponse:
    return api.save_plugin_upload(
        bundle=upload,
        save_as_new=save_as_new,
        auto_enable=True,
        plugin_id=plugin_id,
        name=name,
        user=user,
        db_session=db_session,
    )


def _need_states(
    user: User, plugin_id: UUID, db_session: Session
) -> list[tuple[str, PluginNeedState, int | None]]:
    detail = api.fetch_skill_for_current_user(plugin_id, user, db_session).plugin
    assert detail is not None
    return [(need.name, need.state, need.integration_id) for need in detail.needs]


def test_three_skills_load_as_three_run_time_and_chat_skills(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    saved = _save(
        author, _plugin_zip("trio-kit", ["alpha", "beta", "gamma"]), db_session
    )

    assert (saved.target.kind, saved.target.version_number, saved.enabled) == (
        "new_plugin",
        1,
        True,
    )
    assert (saved.plugin.kind, saved.plugin.name) == ("plugin", "trio-kit")
    assert saved.plugin.plugin is not None
    assert [(skill.path, skill.name) for skill in saved.plugin.plugin.skills] == [
        ("skills/alpha", "alpha"),
        ("skills/beta", "beta"),
        ("skills/gamma", "gamma"),
    ]

    runtime = [
        skill
        for skill in list_runtime_skills_for_user(db_session=db_session, user=author)
        if skill.id == saved.plugin.id
    ]
    assert [
        (folder.path, folder.name) for skill in runtime for folder in skill.folders
    ] == [
        ("skills/alpha", "trio-kit:alpha"),
        ("skills/beta", "trio-kit:beta"),
        ("skills/gamma", "trio-kit:gamma"),
    ]
    chat = [
        (skill.name, skill.path)
        for skill in list_chat_skills(db_session, author, with_sandbox=False)
        if skill.plugin_id == saved.plugin.id
    ]
    assert chat == [
        ("trio-kit:alpha", "skills/alpha"),
        ("trio-kit:beta", "skills/beta"),
        ("trio-kit:gamma", "skills/gamma"),
    ]
    beta = next(
        skill
        for skill in list_chat_skills(db_session, author, with_sandbox=True)
        if skill.name == "trio-kit:beta"
    )
    copied = build_chat_skill_files(beta, author, db_session)
    assert copied is not None
    assert (copied.folder, sorted(copied.files)) == (
        "trio-kit--beta",
        ["trio-kit--beta/SKILL.md", "trio-kit--beta/notes.md"],
    )
    assert copied.files["trio-kit--beta/notes.md"] == b"beta notes"
    assert copied.files["trio-kit--beta/SKILL.md"].startswith(
        b"---\nname: trio-kit:beta\n"
    )


def test_a_command_with_the_name_of_a_skill_saves_as_its_own_chat_skill(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    saved = _save(
        author,
        _plugin_zip("cmd-kit", ["review"], commands=("review",)),
        db_session,
    )

    chat = [
        (skill.name, skill.path)
        for skill in list_chat_skills(db_session, author, with_sandbox=False)
        if skill.plugin_id == saved.plugin.id
    ]
    assert sorted(chat) == [
        ("cmd-kit:command-review", "onyx-commands/command-review"),
        ("cmd-kit:review", "skills/review"),
    ]


def test_same_name_adds_a_version_and_a_non_editor_gets_a_new_plugin(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, editor, viewer = users
    first = _save(author, _plugin_zip("same-kit", ["one"]), db_session)
    plugin_id = first.plugin.id
    apply_plugin_access_change__no_commit(
        [plugin_id],
        PluginAccessChange(
            user_grants=(
                PluginUserGrant(
                    user_id=editor.id, permission=SkillSharePermission.EDITOR
                ),
                PluginUserGrant(
                    user_id=viewer.id, permission=SkillSharePermission.VIEWER
                ),
            )
        ),
        None,
        db_session,
    ).raise_first_failure()
    db_session.commit()

    preview = api.inspect_plugin_upload(
        bundle=_plugin_zip("same-kit", ["one", "two"], version="2.0.0"),
        save_as_new=False,
        user=author,
        db_session=db_session,
    )
    assert preview.target.model_dump() == {
        "kind": "new_version",
        "plugin_id": plugin_id,
        "plugin_name": "same-kit",
        "version_number": 2,
        "name_taken": False,
    }
    second = _save(author, _plugin_zip("same-kit", ["one", "two"]), db_session)

    assert (second.target.kind, second.target.version_number) == ("new_version", 2)
    assert second.plugin.id == plugin_id
    assert {
        (share.user.id, share.permission) for share in second.plugin.user_shares
    } == {
        (editor.id, SkillSharePermission.EDITOR),
        (viewer.id, SkillSharePermission.VIEWER),
    }
    assert second.plugin.enabled is True

    copy_preview = api.inspect_plugin_upload(
        bundle=_plugin_zip("same-kit", ["one"]),
        save_as_new=True,
        user=author,
        db_session=db_session,
    )
    assert (copy_preview.target.plugin_name, copy_preview.target.name_taken) == (
        "same-kit",
        True,
    )
    with pytest.raises(OnyxError) as taken:
        _save(author, _plugin_zip("same-kit", ["one"]), db_session, save_as_new=True)
    assert taken.value.error_code is OnyxErrorCode.CONFLICT
    assert taken.value.extra == {"taken_name": "same-kit"}
    assert "same-kit" in taken.value.detail
    db_session.rollback()
    with pytest.raises(OnyxError) as reserved:
        _save(
            author,
            _plugin_zip("same-kit", ["one"]),
            db_session,
            save_as_new=True,
            name="onyx",
        )
    assert reserved.value.error_code is OnyxErrorCode.INVALID_INPUT
    db_session.rollback()
    copy = _save(
        author,
        _plugin_zip("same-kit", ["one"]),
        db_session,
        save_as_new=True,
        name="same-kit-copy",
    )
    assert (copy.target.kind, copy.plugin.name) == ("new_plugin", "same-kit-copy")

    apply_plugin_access_change__no_commit(
        [plugin_id], PluginAccessChange(publish=True), None, db_session
    ).raise_first_failure()
    db_session.commit()
    published_version_id = db_session.get_one(Plugin, plugin_id).published_version_id
    editor_save = _save(
        editor,
        _plugin_zip("same-kit", ["one", "three"]),
        db_session,
        plugin_id=plugin_id,
    )
    assert (editor_save.target.kind, editor_save.target.version_number) == (
        "new_version",
        3,
    )
    assert editor_save.plugin.id == plugin_id
    db_session.expire_all()
    assert db_session.get_one(Plugin, plugin_id).published_version_id == (
        published_version_id
    )

    viewer_save = _save(viewer, _plugin_zip("same-kit", ["one"]), db_session)
    assert (viewer_save.target.kind, viewer_save.target.plugin_name) == (
        "new_plugin",
        "same-kit",
    )
    assert viewer_save.plugin.id != plugin_id

    db_session.expire_all()
    assert (
        db_session.scalar(
            select(func.count()).where(PluginVersion.plugin_id == plugin_id)
        )
        == 3
    )


def test_an_invalid_zip_gives_the_reason_and_saves_nothing(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    upload = _plugin_zip("empty-kit", [])

    with pytest.raises(OnyxError) as error:
        _save(author, upload, db_session)

    assert error.value.detail == NO_SKILL_OR_MCP_SERVER
    db_session.rollback()
    assert (
        db_session.scalar(
            select(func.count()).where(Plugin.author_user_id == author.id)
        )
        == 0
    )


def test_a_plugin_with_more_than_500_files_uploads(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as bundle_zip:
        bundle_zip.writestr(
            "many-kit/.claude-plugin/plugin.json",
            json.dumps({"name": "many-kit", "version": "1.0.0"}),
        )
        bundle_zip.writestr("many-kit/skills/many/SKILL.md", _skill_md("many"))
        for index in range(600):
            bundle_zip.writestr(f"many-kit/skills/many/refs/{index}.md", "x")

    saved = _save(
        author,
        UploadFile(file=io.BytesIO(output.getvalue()), filename="many-kit.zip"),
        db_session,
    )

    assert saved.target.kind == "new_plugin"
    assert (
        db_session.scalar(
            select(PluginVersion.file_count).where(
                PluginVersion.plugin_id == saved.plugin.id
            )
        )
        == 602
    )


def test_need_states_match_integrations_by_url_and_give_no_access(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    integration_ids: list[int],
) -> None:
    author, owner, _ = users
    available, _ = make_mcp_integration(
        db_session, server_url="HTTPS://MCP.Plugin-Upload.test:443/mcp/", name="Main"
    )
    give_access(db_session, [available])
    twin_a, _ = make_mcp_integration(
        db_session, server_url="https://twin.test/mcp", name="Twin A"
    )
    twin_b, _ = make_mcp_integration(
        db_session, server_url="https://twin.test/mcp/", name="Twin B"
    )
    give_access(db_session, [twin_a, twin_b])
    private, _ = make_mcp_integration(
        db_session, server_url="https://private.test/mcp", name="Private"
    )
    give_access(db_session, [private], for_everyone=False, owner_user_id=owner.id)
    gone, _ = make_mcp_integration(
        db_session, server_url="https://gone.test/mcp", name="Gone"
    )
    give_access(db_session, [gone])
    integration_ids.extend([available.id, twin_a.id, twin_b.id, private.id, gone.id])
    available_id, gone_id = available.id, gone.id

    saved = _save(
        author,
        _plugin_zip(
            "needs-kit",
            ["helper"],
            servers={
                "main": _http(),
                "twins": _http("https://twin.test/mcp"),
                "private": _http("https://private.test/mcp"),
                "gone": _http("https://gone.test/mcp"),
                "local": {"command": "npx", "args": ["server"]},
            },
        ),
        db_session,
    )
    plugin_id = saved.plugin.id
    states = _need_states(author, plugin_id, db_session)
    # A need row takes the name that the admin gave its integration. Two
    # integrations share the twins URL: the need uses one that is on.
    twins = states.pop()
    assert twins[1] is PluginNeedState.CONNECTED
    assert (twins[0], twins[2]) in (("Twin A", twin_a.id), ("Twin B", twin_b.id))
    assert states == [
        ("Gone", PluginNeedState.CONNECTED, gone_id),
        ("local", PluginNeedState.NOT_AVAILABLE, None),
        ("Main", PluginNeedState.CONNECTED, available_id),
        # Off and given to someone else: no access for the author, who does
        # not learn the name or the ID of the integration.
        ("private", PluginNeedState.NOT_AVAILABLE, None),
    ]
    assert (saved.plugin.available_count, saved.plugin.needed_count) == (3, 4)
    assert not db_session.scalars(
        select(Integration__User).where(Integration__User.user_id == author.id)
    ).all()

    delete_integrations(db_session, [gone_id])
    integration_ids.remove(gone_id)
    assert _need_states(author, plugin_id, db_session)[0] == (
        "gone",
        PluginNeedState.NOT_AVAILABLE,
        None,
    )


def test_turning_a_plugin_on_turns_on_its_integrations(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    integration_ids: list[int],
) -> None:
    author, _, _ = users
    integration, _ = make_mcp_integration(
        db_session, server_url=MCP_URL, name="Tracker"
    )
    give_access(db_session, [integration])
    integration_ids.append(integration.id)
    integration_id = integration.id
    saved = _save(
        author,
        _plugin_zip("switch-kit", ["switcher"], servers={"main": _http()}),
        db_session,
    )
    plugin_id = saved.plugin.id
    api.set_skill_enabled_for_current_user(
        plugin_id, SkillEnableRequest(enabled=False), author, db_session
    )
    db_session.execute(
        delete(UserIntegrationPreference).where(
            UserIntegrationPreference.user_id == author.id
        )
    )
    db_session.commit()
    off = api.fetch_skill_for_current_user(plugin_id, author, db_session)
    assert (off.enabled, off.available_count, off.needed_count) == (False, 0, 1)

    on = api.set_skill_enabled_for_current_user(
        plugin_id, SkillEnableRequest(enabled=True), author, db_session
    )

    assert on.plugin is not None
    assert [(need.name, need.state) for need in on.plugin.needs] == [
        ("Tracker", PluginNeedState.CONNECTED)
    ]
    assert (on.enabled, on.available_count, on.needed_count) == (True, 1, 1)
    listed = {
        skill.id: skill
        for skill in api.list_skills_for_current_user(author, db_session).customs
    }
    listed_detail = listed[plugin_id].plugin
    assert listed_detail is not None
    assert (
        listed[plugin_id].kind,
        listed[plugin_id].available_count,
        listed[plugin_id].needed_count,
        [(need.name, need.state) for need in listed_detail.needs],
    ) == ("plugin", 1, 1, [("Tracker", PluginNeedState.CONNECTED)])
    assert db_session.scalar(
        select(UserIntegrationPreference.enabled).where(
            UserIntegrationPreference.user_id == author.id,
            UserIntegrationPreference.integration_id == integration_id,
        )
    )


def test_chat_names_the_integrations_a_loaded_plugin_cannot_use(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    _save(
        author,
        _plugin_zip("missing-kit", ["missing"], servers={"tracker": _http()}),
        db_session,
    )

    catalog = skills_catalog(
        [
            SkillsListTool(
                author,
                SKILL_READ_SHAPES[ToolFamily.OPENAI],
                with_sandbox=False,
            )
        ],
        list_chat_skills(db_session, author, with_sandbox=False),
        200_000,
    )

    assert catalog is not None
    assert catalog.unavailable_integrations == ("tracker",)
    assert catalog.text.endswith(
        "\nSome skills come from plugins that need integrations the user cannot "
        "use now: tracker. If a step needs one, tell the user to add it, turn it "
        "on or sign in under Customize > Integrations."
    )


def test_org_viewers_see_the_published_description_not_a_draft(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, viewer = users
    plugin_id = _save(
        author, _plugin_zip("draft-kit", ["drafted"]), db_session
    ).plugin.id
    apply_plugin_access_change__no_commit(
        [plugin_id], PluginAccessChange(publish=True), None, db_session
    ).raise_first_failure()
    db_session.commit()

    _save(
        author,
        _plugin_zip("draft-kit", ["drafted"], description="Draft."),
        db_session,
    )

    def description(user: User) -> str:
        listed = {
            skill.id: skill.description
            for skill in api.list_skills_for_current_user(user, db_session).customs
        }
        fetched = api.fetch_skill_for_current_user(plugin_id, user, db_session)
        assert listed[plugin_id] == fetched.description
        return fetched.description

    assert description(viewer) == "Kit."
    assert description(author) == "Draft."


def test_plugin_versions_preview_and_restore(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    first = _save(
        author,
        _plugin_zip("restore-kit", ["kept"], servers={"main": _http()}),
        db_session,
    )
    plugin_id = first.plugin.id
    _save(
        author,
        _plugin_zip("restore-kit", ["kept", "added"], description="Two."),
        db_session,
    )
    versions = api.list_custom_skill_versions(plugin_id, author, db_session)
    second_id, first_id = versions[0].id, versions[1].id

    preview = api.preview_custom_skill_version(plugin_id, first_id, author, db_session)

    assert (preview.description, preview.instructions_markdown) == ("Kit.", "")
    assert preview.plugin is not None
    assert [skill.name for skill in preview.plugin.skills] == ["kept"]
    assert [(need.name, need.state) for need in preview.plugin.needs] == [
        ("main", PluginNeedState.NOT_AVAILABLE)
    ]
    assert [file.path for file in preview.files] == [
        ".claude-plugin/plugin.json",
        ".mcp.json",
        "skills/kept/SKILL.md",
        "skills/kept/notes.md",
    ]

    restored = api.restore_custom_skill_version(
        plugin_id,
        first_id,
        SkillVersionRestoreRequest(base_version_id=second_id),
        author,
        db_session,
    )

    assert restored.current_version_id is not None
    assert restored.current_version_number == 3
    assert restored.description == "Kit."
    assert restored.plugin is not None
    assert [skill.name for skill in restored.plugin.skills] == ["kept"]
    again = api.restore_custom_skill_version(
        plugin_id,
        first_id,
        SkillVersionRestoreRequest(base_version_id=restored.current_version_id),
        author,
        db_session,
    )
    assert again.current_version_id == restored.current_version_id
    with pytest.raises(OnyxError):
        api.restore_custom_skill_version(
            plugin_id,
            first_id,
            SkillVersionRestoreRequest(base_version_id=second_id),
            author,
            db_session,
        )


def test_a_shown_version_gives_the_detail_and_counts_of_that_version(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    first = _save(
        author,
        _plugin_zip("shown-kit", ["kept"], servers={"main": _http()}),
        db_session,
    )
    _save(author, _plugin_zip("shown-kit", ["kept", "added"]), db_session)
    plugin = db_session.get_one(Plugin, first.plugin.id)
    versions = api.list_custom_skill_versions(plugin.id, author, db_session)
    assert [version.manifest_version for version in versions] == ["1.0.0", "1.0.0"]
    first_id = versions[1].id

    shown = skill_response_for_user(
        plugin,
        author,
        db_session,
        shown_version_id=first_id,
        include_plugin_detail=True,
    )

    assert shown.current_version_id == first_id
    assert shown.plugin is not None
    assert [skill.name for skill in shown.plugin.skills] == ["kept"]
    assert [need.name for need in shown.plugin.needs] == ["main"]
    assert shown.needed_count == 1
    current = skill_response_for_user(
        plugin, author, db_session, include_plugin_detail=True
    )
    assert current.plugin is not None
    assert [skill.name for skill in current.plugin.skills] == ["added", "kept"]
    assert current.needed_count == 0


def test_bulk_enable_turns_on_the_integrations_of_a_plugin(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    integration_ids: list[int],
) -> None:
    author, _, _ = users
    integration, _ = make_mcp_integration(db_session, server_url=MCP_URL)
    give_access(db_session, [integration])
    integration_ids.append(integration.id)
    plugin_id = _save(
        author,
        _plugin_zip("bulk-kit", ["bulked"], servers={"main": _http()}),
        db_session,
    ).plugin.id
    api.bulk_update_skills(
        SkillBulkActionRequest(skill_ids=[plugin_id], action="disable"),
        author,
        db_session,
    )
    db_session.execute(
        delete(UserIntegrationPreference).where(
            UserIntegrationPreference.user_id == author.id
        )
    )
    db_session.commit()

    result = api.bulk_update_skills(
        SkillBulkActionRequest(skill_ids=[plugin_id], action="enable"),
        author,
        db_session,
    )

    assert (result.succeeded, result.failed) == ([plugin_id], [])
    on = api.fetch_skill_for_current_user(plugin_id, author, db_session)
    assert (on.enabled, on.available_count, on.needed_count) == (True, 1, 1)


def test_bulk_enable_turns_on_the_needs_of_all_plugins_in_one_pass(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    integration_ids: list[int],
) -> None:
    author, _, _ = users
    other_url = "https://other.plugin-upload.test/mcp"
    shared, _ = make_mcp_integration(db_session, server_url=MCP_URL)
    other, _ = make_mcp_integration(db_session, server_url=other_url)
    give_access(db_session, [shared, other])
    integration_ids.extend([shared.id, other.id])
    expected_on = {shared.id, other.id}
    bundles: list[tuple[str, dict[str, object] | None]] = [
        ("bulk-one", {"main": _http()}),
        ("bulk-two", {"main": _http(), "other": _http(other_url)}),
        ("bulk-three", None),
    ]
    plugin_ids = [
        _save(
            author, _plugin_zip(name, [f"{name}-skill"], servers=servers), db_session
        ).plugin.id
        for name, servers in bundles
    ]
    api.bulk_update_skills(
        SkillBulkActionRequest(skill_ids=plugin_ids, action="disable"),
        author,
        db_session,
    )
    db_session.execute(
        delete(UserIntegrationPreference).where(
            UserIntegrationPreference.user_id == author.id
        )
    )
    db_session.commit()

    with (
        patch(
            "onyx.integrations.plugin_needs.list_member_integrations",
            wraps=plugin_needs.list_member_integrations,
        ) as load_integrations,
        patch(
            "onyx.server.features.skill.api.get_versions_needs",
            wraps=api.get_versions_needs,
        ) as load_needs,
    ):
        result = api.bulk_update_skills(
            SkillBulkActionRequest(skill_ids=plugin_ids, action="enable"),
            author,
            db_session,
        )

    assert (sorted(result.succeeded), result.failed) == (sorted(plugin_ids), [])
    assert load_needs.call_count == 1
    assert load_integrations.call_count == 1
    assert (
        set(
            db_session.scalars(
                select(UserIntegrationPreference.integration_id).where(
                    UserIntegrationPreference.user_id == author.id,
                    UserIntegrationPreference.enabled.is_(True),
                )
            )
        )
        == expected_on
    )
    for plugin_id in plugin_ids[:2]:
        on = api.fetch_skill_for_current_user(plugin_id, author, db_session)
        assert on.enabled is True
        assert on.available_count == on.needed_count


def test_bulk_enable_skips_an_integration_the_user_lost_mid_request(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    integration_ids: list[int],
) -> None:
    author, _, _ = users
    lost_url = "https://lost.plugin-upload.test/mcp"
    kept, _ = make_mcp_integration(db_session, server_url=MCP_URL)
    lost, _ = make_mcp_integration(db_session, server_url=lost_url)
    give_access(db_session, [kept, lost])
    integration_ids.extend([kept.id, lost.id])
    bundles: list[tuple[str, dict[str, object] | None]] = [
        ("lost-one", {"main": _http()}),
        ("lost-two", {"main": _http(lost_url)}),
    ]
    plugin_ids = [
        _save(
            author, _plugin_zip(name, [f"{name}-skill"], servers=servers), db_session
        ).plugin.id
        for name, servers in bundles
    ]
    api.bulk_update_skills(
        SkillBulkActionRequest(skill_ids=plugin_ids, action="disable"),
        author,
        db_session,
    )
    db_session.execute(
        delete(UserIntegrationPreference).where(
            UserIntegrationPreference.user_id == author.id
        )
    )
    db_session.commit()

    load = plugin_needs.list_member_integrations

    def load_then_revoke(
        user: User, session: Session, *, each_integration: bool
    ) -> list[MemberIntegration]:
        loaded = load(user, session, each_integration=each_integration)
        give_access(session, [lost], for_everyone=False)
        return loaded

    with (
        patch(
            "onyx.integrations.plugin_needs.list_member_integrations",
            side_effect=load_then_revoke,
        ),
    ):
        result = api.bulk_update_skills(
            SkillBulkActionRequest(skill_ids=plugin_ids, action="enable"),
            author,
            db_session,
        )

    assert (sorted(result.succeeded), result.failed) == (sorted(plugin_ids), [])
    assert set(
        db_session.scalars(
            select(UserIntegrationPreference.integration_id).where(
                UserIntegrationPreference.user_id == author.id,
                UserIntegrationPreference.enabled.is_(True),
            )
        )
    ) == {kept.id}


def test_a_group_limited_integration_is_no_access_without_its_url(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    integration_ids: list[int],
) -> None:
    author, _, _ = users
    limited_url = "https://limited.plugin-upload.test/mcp"
    integration, _ = make_mcp_integration(
        db_session, server_url=limited_url, name="Limited"
    )
    integration_ids.append(integration.id)
    integration_id = integration.id
    group = make_group(db_session)
    group_id = group.id
    integration.installation_policy = PluginInstallationPolicy.NOT_AVAILABLE
    db_session.add(
        Integration__UserGroup(
            integration_id=integration_id,
            user_group_id=group_id,
            installation_policy=PluginInstallationPolicy.AVAILABLE,
        )
    )
    db_session.commit()
    try:
        plugin_id = _save(
            author,
            _plugin_zip(
                "limited-kit", ["limited"], servers={"main": _http(limited_url)}
            ),
            db_session,
        ).plugin.id

        assert _need_states(author, plugin_id, db_session) == [
            ("Limited", PluginNeedState.NOT_AVAILABLE, integration_id)
        ]
        rows = {row.id: row for row in list_member_integrations(author, db_session)}
        assert rows[integration_id].server_url is None
    finally:
        db_session.rollback()
        db_session.execute(
            delete(Integration__UserGroup).where(
                Integration__UserGroup.user_group_id == group_id
            )
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group_id))
        db_session.commit()


def test_an_editor_share_uploads_a_new_version_of_the_shared_plugin(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, editor, _ = users
    plugin_id = _save(author, _plugin_zip("shared-kit", ["one"]), db_session).plugin.id
    apply_plugin_access_change__no_commit(
        [plugin_id],
        PluginAccessChange(
            user_grants=(
                PluginUserGrant(
                    user_id=editor.id, permission=SkillSharePermission.EDITOR
                ),
            )
        ),
        None,
        db_session,
    ).raise_first_failure()
    db_session.commit()

    saved = _save(
        editor,
        _plugin_zip("shared-kit", ["one", "two"]),
        db_session,
        plugin_id=plugin_id,
    )

    assert (saved.plugin.id, saved.target.kind, saved.target.version_number) == (
        plugin_id,
        "new_version",
        2,
    )


def test_a_plugin_manager_uploads_a_new_version_of_another_users_plugin(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    """An organization-wide MANAGE_PLUGINS holder who is not an admin edits
    every plugin, so Upload New Version adds a version to it."""
    author, manager, _ = users
    group = make_group(db_session)
    group_id = group.id
    add_user_to_group(db_session, manager, group)
    db_session.add(
        PermissionGrant(
            group_id=group_id,
            permission=Permission.MANAGE_PLUGINS,
            grant_source=GrantSource.USER,
        )
    )
    db_session.commit()
    db_session.refresh(manager, ["effective_permissions", "is_group_manager"])
    try:
        assert has_global_permission(manager, Permission.MANAGE_PLUGINS)
        assert not has_global_permission(manager, Permission.FULL_ADMIN_PANEL_ACCESS)
        plugin_id = _save(
            author, _plugin_zip("managed-kit", ["one"]), db_session
        ).plugin.id

        saved = _save(
            manager,
            _plugin_zip("managed-kit", ["one", "two"]),
            db_session,
            plugin_id=plugin_id,
        )

        assert (saved.plugin.id, saved.target.kind, saved.target.version_number) == (
            plugin_id,
            "new_version",
            2,
        )
    finally:
        db_session.rollback()
        db_session.execute(
            delete(PermissionGrant).where(PermissionGrant.group_id == group_id)
        )
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id == group_id)
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id == group_id))
        db_session.commit()


def test_a_group_manager_uploads_a_new_version_of_a_plugin_in_scope(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    """The scope is checked on the plugin the upload names, so a share of
    another plugin with another group does not take the plugin out of scope."""
    author, manager, _ = users
    managed = make_group(db_session)
    other = make_group(db_session)
    group_ids = [managed.id, other.id]
    db_session.add(
        User__UserGroup(user_id=manager.id, user_group_id=managed.id, is_manager=True)
    )
    db_session.commit()
    db_session.refresh(manager, ["effective_permissions", "is_group_manager"])
    try:
        in_scope_id = _save(
            author, _plugin_zip("scoped-kit", ["one"]), db_session
        ).plugin.id
        outside_id = _save(
            author, _plugin_zip("outside-kit", ["one"]), db_session
        ).plugin.id
        _save(author, _plugin_zip("private-kit", ["one"]), db_session)
        for plugin_id, group_id in ((in_scope_id, managed.id), (outside_id, other.id)):
            db_session.add(
                Plugin__UserGroup(
                    plugin_id=plugin_id,
                    user_group_id=group_id,
                    permission=SkillSharePermission.VIEWER,
                )
            )
        db_session.commit()

        in_scope = _save(
            manager,
            _plugin_zip("scoped-kit", ["one", "two"]),
            db_session,
            plugin_id=in_scope_id,
        )
        private = _save(manager, _plugin_zip("private-kit", ["one", "two"]), db_session)

        assert (in_scope.plugin.id, in_scope.target.kind) == (
            in_scope_id,
            "new_version",
        )
        assert (private.target.kind, private.plugin.author_user_id) == (
            "new_plugin",
            manager.id,
        )
    finally:
        db_session.rollback()
        db_session.execute(
            delete(Plugin__UserGroup).where(
                Plugin__UserGroup.user_group_id.in_(group_ids)
            )
        )
        db_session.execute(
            delete(User__UserGroup).where(User__UserGroup.user_group_id.in_(group_ids))
        )
        db_session.execute(delete(UserGroup).where(UserGroup.id.in_(group_ids)))
        db_session.commit()


def test_an_upload_for_a_plugin_adds_a_version_to_that_plugin(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    created_user_ids: list[UUID],
) -> None:
    """An admin who opens another user's published plugin and uploads a new
    version adds it to that plugin, not to a new plugin of their own."""
    author, _, _ = users
    admin = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(admin.id)
    plugin_id = _save(author, _plugin_zip("org-kit", ["one"]), db_session).plugin.id
    plugin = db_session.get(Plugin, plugin_id)
    assert plugin is not None
    publish_skill__no_commit(plugin, None, admin, db_session)
    db_session.commit()

    saved = _save(
        admin, _plugin_zip("org-kit", ["one", "two"]), db_session, plugin_id=plugin_id
    )

    assert (saved.plugin.id, saved.target.kind, saved.target.version_number) == (
        plugin_id,
        "new_version",
        2,
    )
    with pytest.raises(OnyxError, match="holds the plugin other-kit"):
        _save(admin, _plugin_zip("other-kit", ["one"]), db_session, plugin_id=plugin_id)
    skill_zip = io.BytesIO()
    with zipfile.ZipFile(skill_zip, "w") as bundle_zip:
        bundle_zip.writestr("one/SKILL.md", _skill_md("one"))
    for skill_upload in (
        UploadFile(file=io.BytesIO(skill_zip.getvalue()), filename="one.zip"),
        UploadFile(file=io.BytesIO(_skill_md("one").encode()), filename="SKILL.md"),
    ):
        with pytest.raises(OnyxError, match=r"plugin\.json|as a \.zip"):
            _save(admin, skill_upload, db_session, plugin_id=plugin_id)
    assert (
        db_session.scalar(
            select(func.count()).where(PluginVersion.plugin_id == plugin_id)
        )
        == 2
    )

    _save(author, _plugin_zip("copy-kit", ["one"]), db_session)
    copy = _save(
        author,
        _plugin_zip("copy-kit", ["one"]),
        db_session,
        save_as_new=True,
        name="copy-kit-copy",
    )
    assert copy.plugin.name == "copy-kit-copy"
    saved_copy = _save(
        author,
        _plugin_zip("copy-kit", ["one", "two"]),
        db_session,
        plugin_id=copy.plugin.id,
    )
    assert (saved_copy.plugin.id, saved_copy.target.version_number) == (
        copy.plugin.id,
        2,
    )


def test_a_general_upload_adds_no_version_to_another_users_plugin(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    created_user_ids: list[UUID],
) -> None:
    """An admin's general upload of a name another user's plugin has makes the
    admin's own plugin. Upload New Version is the way to change the other."""
    author, _, _ = users
    admin = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(admin.id)
    theirs = _save(author, _plugin_zip("same-name-kit", ["one"]), db_session).plugin
    plugin = db_session.get(Plugin, theirs.id)
    assert plugin is not None
    publish_skill__no_commit(plugin, None, admin, db_session)
    db_session.commit()

    mine = _save(admin, _plugin_zip("same-name-kit", ["one", "two"]), db_session)

    assert mine.plugin.id != theirs.id
    assert mine.target.kind == "new_plugin"
    assert (
        db_session.scalar(
            select(func.count()).where(PluginVersion.plugin_id == theirs.id)
        )
        == 1
    )


def test_an_unchanged_upload_adds_no_version(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    first = _save(author, _plugin_zip("same-files", ["one"]), db_session)
    preview = api.inspect_plugin_upload(
        bundle=_plugin_zip("same-files", ["one"]),
        save_as_new=False,
        user=author,
        db_session=db_session,
    )
    again = _save(author, _plugin_zip("same-files", ["one"]), db_session)

    assert (preview.unchanged, preview.target.version_number) == (True, 1)
    assert first.unchanged is False
    assert (again.unchanged, again.target.kind, again.target.version_number) == (
        True,
        "new_version",
        1,
    )
    assert again.plugin.id == first.plugin.id
    assert (
        db_session.scalar(
            select(func.count()).where(PluginVersion.plugin_id == first.plugin.id)
        )
        == 1
    )


def test_an_upload_of_equal_files_with_other_skills_adds_a_version(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    """A plugin whose current version has other skills than its files hold
    gets a new version from an upload of the same files."""
    author, _, _ = users
    first = _save(author, _plugin_zip("same-files-skills", ["one", "two"]), db_session)
    version_id = db_session.scalar(
        select(Plugin.current_version_id).where(Plugin.id == first.plugin.id)
    )
    deleted = db_session.scalars(
        delete(PluginSkill)
        .where(
            PluginSkill.plugin_version_id == version_id,
            PluginSkill.path == "skills/two",
        )
        .returning(PluginSkill.path)
    ).all()
    assert deleted == ["skills/two"]
    db_session.commit()

    preview = api.inspect_plugin_upload(
        bundle=_plugin_zip("same-files-skills", ["one", "two"]),
        save_as_new=False,
        user=author,
        db_session=db_session,
    )
    again = _save(author, _plugin_zip("same-files-skills", ["one", "two"]), db_session)

    assert (preview.unchanged, preview.target.version_number) == (False, 2)
    assert (again.unchanged, again.target.version_number) == (False, 2)
    current = db_session.scalar(
        select(Plugin.current_version_id).where(Plugin.id == first.plugin.id)
    )
    assert sorted(
        db_session.scalars(
            select(PluginSkill.path).where(PluginSkill.plugin_version_id == current)
        )
    ) == ["skills/one", "skills/two"]


def test_uploads_of_one_new_name_at_the_same_time_make_one_plugin(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    uploads = 6
    start = threading.Barrier(uploads)

    def save(index: int) -> UUID:
        with get_session_with_tenant(
            tenant_id=POSTGRES_DEFAULT_SCHEMA_STANDARD_VALUE
        ) as session:
            user = session.get_one(User, author.id)
            start.wait()
            return _save(
                user,
                _plugin_zip("race-kit", ["one"], description=f"Kit {index}."),
                session,
            ).plugin.id

    with ThreadPoolExecutor(max_workers=uploads) as pool:
        plugin_ids = list(
            pool.map(
                lambda index: contextvars.copy_context().run(save, index),
                range(uploads),
            )
        )

    assert len(set(plugin_ids)) == 1
    db_session.expire_all()
    assert (
        db_session.scalar(
            select(func.count()).where(PluginVersion.plugin_id == plugin_ids[0])
        )
        == uploads
    )


def test_an_admin_list_marks_a_members_private_plugin_not_member_visible(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    created_user_ids: list[UUID],
) -> None:
    author, _, _ = users
    admin = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(admin.id)
    private = _save(author, _plugin_zip("private-kit", ["one"]), db_session)
    own = _save(admin, _plugin_zip("admin-kit", ["two"]), db_session)

    listed = {
        skill.id: skill.member_visible
        for skill in api.list_skills_for_current_user(admin, db_session).customs
    }

    assert (listed[private.plugin.id], listed[own.plugin.id]) == (False, True)


def test_the_list_gives_the_skills_of_each_plugin(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    kit = _save(author, _plugin_zip("listed-kit", ["draft", "review"]), db_session)

    listed = next(
        skill
        for skill in api.list_skills_for_current_user(author, db_session).customs
        if skill.id == kit.plugin.id
    )

    assert listed.plugin is not None
    assert [skill.name for skill in listed.plugin.skills] == ["draft", "review"]
    assert listed.plugin.manifest is not None
    assert listed.plugin.manifest.name == "listed-kit"


def test_a_viewer_reads_the_instructions_of_one_skill_in_a_plugin(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, viewer, outsider = users
    saved = _save(author, _plugin_zip("read-kit", ["one", "two"]), db_session)
    apply_plugin_access_change__no_commit(
        [saved.plugin.id],
        PluginAccessChange(
            user_grants=(
                PluginUserGrant(
                    user_id=viewer.id, permission=SkillSharePermission.VIEWER
                ),
            )
        ),
        None,
        db_session,
    ).raise_first_failure()
    db_session.commit()

    read = api.preview_skill_for_current_user(
        saved.plugin.id, "skills/two", user=viewer, db_session=db_session
    )
    notes = api.read_skill_file_for_current_user(
        saved.plugin.id, "skills/two/notes.md", viewer
    )

    assert read.instructions_markdown.strip() == "Steps."
    assert [file.path for file in read.files] == ["notes.md"]
    assert notes.text == "two notes"
    with pytest.raises(OnyxError):
        api.preview_skill_for_current_user(
            saved.plugin.id, "skills/two", user=outsider, db_session=db_session
        )
    with pytest.raises(OnyxError):
        api.read_skill_file_for_current_user(
            saved.plugin.id, "skills/two/notes.md", outsider
        )


def test_a_plugin_whose_skill_name_another_plugin_uses_is_saved_on(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    author, _, _ = users
    _save(author, _plugin_zip("first-kit", ["clash"]), db_session)

    preview = api.inspect_plugin_upload(
        bundle=_plugin_zip("second-kit", ["clash", "other"]),
        save_as_new=False,
        user=author,
        db_session=db_session,
    )
    saved = _save(author, _plugin_zip("second-kit", ["clash", "other"]), db_session)

    assert (preview.will_enable, saved.enabled) == (True, True)
    assert {
        skill.name for skill in list_chat_skills(db_session, author, with_sandbox=False)
    } >= {"first-kit:clash", "second-kit:clash", "second-kit:other"}


def test_a_plugin_skill_with_a_built_in_name_keeps_it_and_onyx_is_reserved(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
) -> None:
    """Built-ins are in the ``onyx`` namespace, so a plugin's skill can have a
    built-in's name and both load. Only a plugin named ``onyx`` is refused."""
    author, _, _ = users
    saved = _save(author, _plugin_zip("kit", ["pptx", "onyx"]), db_session)

    assert saved.enabled is True
    chat = {
        skill.name: skill
        for skill in list_chat_skills(db_session, author, with_sandbox=True)
        if skill.plugin_id == saved.plugin.id or skill.built_in_skill_id == "pptx"
    }
    assert sorted(chat) == ["kit:onyx", "kit:pptx", "onyx:pptx"]
    assert (chat["onyx:pptx"].folder, chat["kit:pptx"].folder) == (
        "onyx--pptx",
        "kit--pptx",
    )
    plugin_files = build_chat_skill_files(chat["kit:pptx"], author, db_session)
    built_in_files = build_chat_skill_files(chat["onyx:pptx"], author, db_session)
    assert plugin_files is not None and built_in_files is not None
    assert plugin_files.files["kit--pptx/SKILL.md"].startswith(b"---\nname: kit:pptx\n")
    assert "onyx--pptx/editing.md" in built_in_files.files
    assert not any(path.startswith("onyx--") for path in plugin_files.files)

    with pytest.raises(OnyxError) as reserved:
        api.inspect_plugin_upload(
            bundle=_plugin_zip("onyx", ["notes"]),
            save_as_new=False,
            user=author,
            db_session=db_session,
        )
    assert reserved.value.error_code is OnyxErrorCode.INVALID_INPUT
    assert "'onyx' is reserved" in reserved.value.detail


def test_a_new_version_of_an_enabled_plugin_turns_on_its_new_integrations(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    integration_ids: list[int],
) -> None:
    author, _, _ = users
    integration, _ = make_mcp_integration(
        db_session, server_url=MCP_URL, name="Tracker"
    )
    give_access(db_session, [integration])
    integration_ids.append(integration.id)
    integration_id = integration.id
    plugin_id = _save(author, _plugin_zip("grow-kit", ["one"]), db_session).plugin.id

    preview = api.inspect_plugin_upload(
        bundle=_plugin_zip("grow-kit", ["one"], servers={"main": _http()}),
        save_as_new=False,
        user=author,
        db_session=db_session,
    )
    saved = _save(
        author, _plugin_zip("grow-kit", ["one"], servers={"main": _http()}), db_session
    )

    assert preview.will_enable is True
    assert saved.enabled is True
    assert _need_states(author, plugin_id, db_session) == [
        ("Tracker", PluginNeedState.CONNECTED, integration_id)
    ]


def test_requested_servers_list_organization_plugins_missing_servers(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    integration_ids: list[int],
    created_user_ids: list[UUID],
) -> None:
    """A published plugin's server with no integration is requested; a
    matched server and a server of a private plugin are not. An integration
    that is Off and given to someone else meets the request too."""
    author, _, _ = users
    admin = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(admin.id)
    added, _ = make_mcp_integration(db_session, server_url=MCP_URL)
    give_access(db_session, [added])
    integration_ids.append(added.id)
    missing = "https://missing.plugin-upload.test/mcp"
    off_url = "https://off.plugin-upload.test/mcp"
    off_one, _ = make_mcp_integration(db_session, server_url=off_url)
    give_access(db_session, [off_one], for_everyone=False, owner_user_id=author.id)
    integration_ids.append(off_one.id)
    published_id = _save(
        author,
        _plugin_zip(
            "requests-kit",
            ["one"],
            servers={
                "missing": _http(f"{missing}?client=claude-code-plugin"),
                "added": _http(),
                "off": _http(off_url),
            },
        ),
        db_session,
    ).plugin.id
    plugin = db_session.get(Plugin, published_id)
    assert plugin is not None
    publish_skill__no_commit(plugin, None, admin, db_session)
    db_session.commit()
    _save(
        author,
        _plugin_zip(
            "private-kit",
            ["one"],
            servers={"private": _http("https://private.plugin-upload.test/mcp")},
        ),
        db_session,
    )

    requested = {
        server.url: [plugin.name for plugin in server.plugins]
        for server in plugin_needs.requested_servers(admin, db_session)
        if "plugin-upload.test" in server.url
    }

    assert requested == {f"{missing}?client=claude-code-plugin": ["requests-kit"]}


def test_requested_servers_give_one_request_for_each_catalog_entry(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
    users: tuple[User, User, User],
    created_user_ids: list[UUID],
) -> None:
    """Two servers of one catalog entry are one request, which names the entry
    so that the admin sets up an integration from it."""
    author, _, _ = users
    admin = make_user(db_session, is_admin=True)
    db_session.commit()
    created_user_ids.append(admin.id)
    google = CATALOG["google_workspace"]
    docs, sheets = (google.product(key) for key in ("docs", "sheets"))
    assert docs is not None and sheets is not None
    plugin_id = _save(
        author,
        _plugin_zip(
            "workspace-kit",
            ["one"],
            servers={"docs": _http(docs.url), "sheets": _http(sheets.url)},
        ),
        db_session,
    ).plugin.id
    plugin = db_session.get(Plugin, plugin_id)
    assert plugin is not None
    publish_skill__no_commit(plugin, None, admin, db_session)
    db_session.commit()

    requested = [
        (server.catalog_key, server.name, [p.name for p in server.plugins])
        for server in plugin_needs.requested_servers(admin, db_session)
        if any(p.id == plugin_id for p in server.plugins)
    ]

    assert requested == [("google_workspace", google.name, ["workspace-kit"])]
