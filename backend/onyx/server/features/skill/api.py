from base64 import b64encode
from collections.abc import Callable, Iterable
from typing import Annotated, NamedTuple
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import Field, ValidationError
from sqlalchemy.orm import Session

from onyx.auth.permissions import (
    has_global_permission,
    require_permission,
)
from onyx.db.engine.sql_engine import get_session, get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.models import Plugin, PluginVersion, User
from onyx.db.plugin import (
    ORGANIZATION_LIBRARY_ID,
    VersionReviewStatus,
    check_sharing_allowed,
    find_upload_target,
    get_organization_library_default,
    get_plugin_current_version_id,
    get_plugin_version,
    get_stored_version_content,
    get_user_uploads_id,
    get_versions_manifests,
    get_versions_needs,
    list_plugin_activity,
    list_plugin_versions,
    lock_plugin,
    next_version_number,
    plugin_name_taken,
    plugin_user_counts,
    refuse_if_synced,
    set_marketplace_default__no_commit,
    unchanged_current_version,
    version_is_skill,
)
from onyx.db.plugin_access import (
    get_version_user_runs,
    get_versions_user_runs,
)
from onyx.db.skill import (
    SkillSharingChange,
    StoredSkill,
    add_uploaded_plugin_version__no_commit,
    approve_skill_review__no_commit,
    bulk_share_skills__no_commit,
    bulk_update_skill__no_commit,
    create_custom_skill__no_commit,
    create_skill_from_bundle__no_commit,
    create_uploaded_plugin__no_commit,
    delete_skill_for_user__no_commit,
    deny_skill_review__no_commit,
    enable_new_skill__no_commit,
    ensure_can_edit_org_visibility,
    fetch_editable_skill,
    fetch_new_skill_owner,
    fetch_skill,
    find_chat_skill,
    list_chat_skills,
    list_review_requests,
    list_skills,
    lock_skill_for_save,
    publish_skill__no_commit,
    replace_skill_bundle,
    restore_plugin_version__no_commit,
    set_skill_enabled_for_user,
    share_skill__no_commit,
    skill_enabled_for_user,
    transfer_skill_ownership,
)
from onyx.db.skill_limit import lock_user_skill_preferences, users_past_write_limit
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.file_store.serving import build_content_disposition
from onyx.file_store.staging import delete_files_best_effort
from onyx.integrations.plugin_needs import (
    can_add_own_integrations,
    can_set_up_integrations,
    member_need_views,
    needs_of_versions,
    turn_on_needed_integrations__no_commit,
)
from onyx.integrations.service import list_member_integrations
from onyx.microvm.availability import sandbox_tools_available
from onyx.server.features.skill.models import (
    ChatSkillFilesResponse,
    GitHubImportedSkill,
    GitHubSkillNotImported,
    GitHubSkillsImportResponse,
    OrganizationLibraryDefaultAccess,
    PluginUploadPreview,
    PluginUploadResponse,
    PluginUploadSkill,
    PluginUploadTarget,
    PluginUsageResponse,
    SkillBulkActionRequest,
    SkillBulkFailure,
    SkillBulkResponse,
    SkillBulkShareRequest,
    SkillBundleInspectResponse,
    SkillCreateRequest,
    SkillEditableDetailResponse,
    SkillEnableRequest,
    SkillFileResponse,
    SkillLimitUsersResponse,
    SkillPatchRequest,
    SkillPreviewResponse,
    SkillPublishRequest,
    SkillResponse,
    SkillReviewDenyRequest,
    SkillReviewRequestResponse,
    SkillShareRequest,
    SkillsList,
    SkillVersionFileResponse,
    SkillVersionPreviewResponse,
    SkillVersionResponse,
    SkillVersionRestoreRequest,
    TransferSkillOwnershipRequest,
)
from onyx.server.features.skill.response_helpers import (
    plugin_version_detail,
    skill_preview_response,
    skill_response_for_user,
    skills_list_response_for_user,
)
from onyx.server.settings.store import load_settings
from onyx.skills.built_in import BuiltInSkillDefinition, skills_for_tools
from onyx.skills.bundle import (
    SKILL_MD_NAME,
    build_single_file_bundle,
    build_skill_md,
    bundle_files_from_manifest,
    check_skill_md_size,
    compute_bundle_manifest,
    compute_bundle_sha256,
    diff_file_manifests,
    inspect_custom_bundle,
    normalize_custom_bundle,
    open_bundle_zip,
    read_bundle_file,
    read_custom_bundle_instructions,
    read_stored_bundle_text,
    rewrite_custom_bundle_skill_md,
    update_custom_bundle_files,
)
from onyx.skills.content import (
    read_builtin_skill_file,
    read_skill_bundle_blob,
    read_version_bundle,
    read_version_contents,
    read_version_manifest,
)
from onyx.skills.ingest import (
    IngestedBundle,
    delete_bundle_blob,
    ingest_skill_bundle,
    ingested_skill_bundle,
    stored_plugin_bundle,
)
from onyx.skills.limits import SKILL_WRITE_MAX_BYTES, SKILL_WRITE_MAX_FILES
from onyx.skills.metadata import parse_skill_document
from onyx.skills.models import (
    GITHUB_SKILL_MAX_COUNT,
    ChatSkill,
    FileChange,
    PluginActivityEvent,
    PluginBundle,
    PluginManifest,
    SkillBundleFile,
)
from onyx.skills.naming import name_error
from onyx.skills.plugin_bundle import read_plugin_bundle
from onyx.skills.skill_files import read_custom_skill_files

plugin_router = APIRouter(prefix="/plugins")

_BUNDLE_CLEANUP = "skill bundle cleanup"


def _parse_skill_sharing(sharing: str | None) -> SkillShareRequest | None:
    try:
        return SkillShareRequest.model_validate_json(sharing) if sharing else None
    except ValidationError as exc:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Invalid skill sharing settings."
        ) from exc


class _BundleSource(NamedTuple):
    path: str
    name: str
    ingest: Callable[[FileStore], IngestedBundle]


def _import_skill_bundles(
    sources: list[_BundleSource],
    not_imported: list[GitHubSkillNotImported],
    change: SkillSharingChange | None,
    auto_enable: bool,
    user: User,
    db_session: Session,
) -> GitHubSkillsImportResponse:
    """Store each bundle and create its skill in its own savepoint, then
    commit once. A rejected skill drops its blob and lands in not_imported; a
    failed commit drops every blob."""
    # Read before the commit, so a failed read imports nothing.
    publishing_policy = load_settings(raise_on_error=True).plugin_publishing
    file_store = get_default_file_store()
    created: list[Plugin] = []
    bundle_file_ids: list[str] = []
    try:
        for source in sources:
            try:
                ingested = source.ingest(file_store)
            except OnyxError as exc:
                not_imported.append(
                    GitHubSkillNotImported(
                        path=source.path, name=source.name, reason=exc.detail
                    )
                )
                continue
            bundle_file_ids.append(ingested.bundle_file_id)
            try:
                skill = create_skill_from_bundle__no_commit(
                    ingested, change, auto_enable, user, db_session
                )
            except OnyxError as exc:
                delete_bundle_blob(file_store, bundle_file_ids.pop())
                not_imported.append(
                    GitHubSkillNotImported(
                        path=source.path, name=source.name, reason=exc.detail
                    )
                )
                continue
            created.append(skill)
        db_session.commit()
    except Exception:
        for file_id in bundle_file_ids:
            delete_bundle_blob(file_store, file_id)
        raise
    return GitHubSkillsImportResponse(
        imported=[
            GitHubImportedSkill(
                skill=skill_response_for_user(
                    skill,
                    user,
                    db_session,
                    include_share_details=True,
                    publishing_policy=publishing_policy,
                )
            )
            for skill in created
        ],
        not_imported=not_imported,
    )


def _skill_name(skill: Plugin, db_session: Session) -> str:
    """The name in the current version's SKILL.md. A rename changes only
    ``Plugin.name``, so a renamed skill keeps its former name here."""
    name = get_stored_version_content(skill.current_version_id, db_session).name
    if name is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
    return name


def _bundle_to_edit(skill: Plugin, user: User, db_session: Session) -> bytes:
    """The bundle of the version an edit starts from. Takes the save locks,
    the order of every save and toggle, and holds them to the save, so the
    current version cannot move under the edit."""
    lock_skill_for_save(skill, user, db_session)
    return read_version_bundle(
        skill.current_version_id,
        get_stored_version_content(skill.current_version_id, db_session),
    )


def _editable_skill_response(
    skill: Plugin,
    user: User,
    db_session: Session,
    version_id: UUID | None = None,
) -> SkillEditableDetailResponse:
    """The skill at ``version_id``, by default its current version. A write
    passes the version it made, so a caller that chains writes bases the next
    one on that version and not on a newer save by someone else."""
    if version_id is None:
        version_id = get_plugin_current_version_id(skill.id, db_session)
    if version_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill has no plugin version.")
    is_skill = version_is_skill(version_id, db_session)
    response = skill_response_for_user(
        skill,
        user,
        db_session,
        include_share_details=True,
        shown_version_id=version_id,
        include_plugin_detail=not is_skill,
    )
    if not is_skill:
        return SkillEditableDetailResponse(
            **response.model_dump(),
            instructions_markdown="",
            files=_version_files(version_id, db_session),
        )
    bundle_contents = read_version_contents(version_id, db_session)
    return SkillEditableDetailResponse(
        **response.model_dump(),
        instructions_markdown=bundle_contents.instructions_markdown,
        files=bundle_contents.files,
    )


def _version_files(version_id: UUID, db_session: Session) -> list[SkillBundleFile]:
    file_manifest = get_stored_version_content(version_id, db_session).file_manifest
    return bundle_files_from_manifest(file_manifest or [])


def _replace_skill_bundle_from_editor(
    skill: Plugin,
    bundle_bytes: bytes,
    base_version_id: UUID | None,
    user: User,
    db_session: Session,
) -> SkillEditableDetailResponse:
    """Save an editor file change as a new plugin version. A change that leaves
    the files as they are adds no version."""
    file_store = get_default_file_store()
    name = _skill_name(skill, db_session)
    with ingested_skill_bundle(
        bundle_bytes,
        f"{name}.zip",
        file_store,
        expected_name=name,
        # update_custom_bundle_files applied the limits that fit each edit.
        upload_limits=False,
    ) as ingested:
        version = replace_skill_bundle(
            skill=skill,
            ingested=ingested,
            base_version_id=base_version_id,
            user=user,
            skip_if_unchanged=True,
            previous_manifest=lambda: compute_bundle_manifest(
                _bundle_to_edit(skill, user, db_session)
            ),
            db_session=db_session,
        )
        created_version_id = version.id if version is not None else None
        db_session.commit()

    if created_version_id is None:
        delete_bundle_blob(file_store, ingested.bundle_file_id)
        return _editable_skill_response(skill, user, db_session, base_version_id)
    db_session.expire(skill)
    return _editable_skill_response(skill, user, db_session, created_version_id)


@plugin_router.get("")
def list_skills_for_current_user(
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillsList:
    rows = list_skills(user=user, db_session=db_session)
    return skills_list_response_for_user(rows, user, db_session)


@plugin_router.get("/chat-skills")
def list_chat_skills_for_current_user(
    user: User = Depends(require_permission(Permission.READ_CHAT)),
    db_session: Session = Depends(get_session),
) -> list[ChatSkill]:
    """The skills that the user's chat agents get, for the `/` picker. The
    built-ins that need the sandbox are in it when the deployment has chat VMs."""
    return skills_for_tools(
        list_chat_skills(db_session, user, with_sandbox=sandbox_tools_available()), ()
    )


@plugin_router.get("/chat-skills/files")
def read_chat_skill_files_for_current_user(
    name: str,
    path: str | None = None,
    user: User = Depends(require_permission(Permission.READ_CHAT)),
    db_session: Session = Depends(get_session),
) -> ChatSkillFilesResponse:
    """The files of the user's custom chat skill `name`, or only the file at
    `path`, for an MCP client that runs the skill itself. A built-in runs
    only in Onyx."""
    skill = find_chat_skill(name, db_session, user, with_sandbox=False)
    if skill is None or skill.built_in_skill_id is not None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"No custom skill is named '{name}'.")
    files = read_custom_skill_files(skill, user, db_session, path)
    if not files:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"The files of skill '{name}' cannot be read."
        )
    return ChatSkillFilesResponse(
        version_id=skill.version_id,
        files={path: b64encode(content).decode() for path, content in files.items()},
    )


@plugin_router.post("/bulk")
def bulk_update_skills(
    request: Annotated[
        SkillBulkShareRequest | SkillBulkActionRequest,
        Field(discriminator="action"),
    ],
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillBulkResponse:
    succeeded: list[UUID] = []
    failed: list[SkillBulkFailure] = []
    deleted_file_ids: list[str] = []
    if isinstance(request, SkillBulkShareRequest):
        shared = bulk_share_skills__no_commit(
            request.skill_ids, request.sharing.to_change(), user, db_session
        )
        succeeded = shared.succeeded
        failed = [
            SkillBulkFailure(skill_id=skill_id, detail=detail)
            for skill_id, detail in shared.failed
        ]
    else:
        for skill_id in sorted(set(request.skill_ids)):
            try:
                with db_session.begin_nested():
                    item_file_ids = bulk_update_skill__no_commit(
                        skill_id, request.action, user, db_session
                    )
            except OnyxError as exc:
                failed.append(SkillBulkFailure(skill_id=skill_id, detail=exc.detail))
                continue
            succeeded.append(skill_id)
            deleted_file_ids.extend(item_file_ids)
        if request.action == "enable":
            _turn_on_needs__no_commit(succeeded, user, db_session)
    db_session.commit()
    delete_files_best_effort(deleted_file_ids, context=_BUNDLE_CLEANUP)
    return SkillBulkResponse(succeeded=succeeded, failed=failed)


@plugin_router.put("/{plugin_id}/enabled")
def set_skill_enabled_for_current_user(
    plugin_id: UUID,
    request: SkillEnableRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    skill = set_skill_enabled_for_user(
        skill_id=plugin_id,
        enabled=request.enabled,
        user=user,
        db_session=db_session,
    )
    if request.enabled:
        _turn_on_needs__no_commit([skill.id], user, db_session)
    db_session.commit()
    return skill_response_for_user(
        skill, user, db_session, include_plugin_detail=isinstance(skill, Plugin)
    )


def _turn_on_needs__no_commit(
    skill_ids: Iterable[UUID], user: User, db_session: Session
) -> bool:
    """Turn on the connected integrations that the plugin versions the user
    runs need."""
    version_ids = get_versions_user_runs(skill_ids, user.id, db_session)
    return turn_on_needed_integrations__no_commit(
        user,
        [
            need
            for needs in get_versions_needs(version_ids, db_session).values()
            for need in needs
        ],
        db_session,
    )


@plugin_router.get("/review-requests")
def list_skill_review_requests(
    _: User = Depends(require_permission(Permission.MANAGE_PLUGINS)),
    db_session: Session = Depends(get_session),
) -> list[SkillReviewRequestResponse]:
    return [
        SkillReviewRequestResponse.model_validate(row, from_attributes=True)
        for row in list_review_requests(db_session)
    ]


@plugin_router.get("/usage")
def list_plugin_usage(
    user: User = Depends(require_permission(Permission.MANAGE_PLUGINS)),
    db_session: Session = Depends(get_session),
) -> list[PluginUsageResponse]:
    """Each plugin of the caller's plugin list that a user used in chat in the
    last ``PLUGIN_USAGE_DAYS`` days."""
    return [
        PluginUsageResponse(plugin_id=plugin_id, users=users)
        for plugin_id, users in plugin_user_counts(user, db_session).items()
    ]


@plugin_router.get("/organization-library/default-access")
def get_organization_library_default_access(
    _: User = Depends(require_permission(Permission.MANAGE_PLUGINS)),
    db_session: Session = Depends(get_session),
) -> OrganizationLibraryDefaultAccess:
    return OrganizationLibraryDefaultAccess(
        installation_policy=get_organization_library_default(db_session)
    )


@plugin_router.put("/organization-library/default-access")
def set_organization_library_default_access(
    request: OrganizationLibraryDefaultAccess,
    _: User = Depends(require_permission(Permission.MANAGE_PLUGINS)),
    db_session: Session = Depends(get_session),
) -> OrganizationLibraryDefaultAccess:
    set_marketplace_default__no_commit(
        ORGANIZATION_LIBRARY_ID, request.installation_policy, db_session
    )
    db_session.commit()
    return OrganizationLibraryDefaultAccess(
        installation_policy=request.installation_policy
    )


@plugin_router.get("/users-over-limit")
def list_users_over_skill_limit(
    _: User = Depends(require_permission(Permission.MANAGE_PLUGINS)),
    db_session: Session = Depends(get_session),
) -> SkillLimitUsersResponse:
    """Active users past 500 MB or 5,000 files of skills, with how many of
    their skills the run-time limit leaves out."""
    return SkillLimitUsersResponse(
        max_bytes=SKILL_WRITE_MAX_BYTES,
        max_files=SKILL_WRITE_MAX_FILES,
        users=users_past_write_limit(db_session),
    )


@plugin_router.get("/{plugin_id}")
def fetch_skill_for_current_user(
    plugin_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    skill = _visible_skill(plugin_id, user, db_session)
    return skill_response_for_user(
        skill, user, db_session, include_plugin_detail=isinstance(skill, Plugin)
    )


@plugin_router.get("/{plugin_id}/preview")
def preview_skill_for_current_user(
    plugin_id: UUID,
    path: str = "",
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillPreviewResponse:
    """The instructions and supporting files of the skill the user runs.
    `path` names one skill of a plugin, such as `skills/plan`."""
    skill = _visible_skill(plugin_id, user, db_session)
    return skill_preview_response(skill, user, db_session, path)


@plugin_router.get("/{plugin_id}/file")
def read_skill_file_for_current_user(
    plugin_id: UUID,
    path: str,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> SkillFileResponse:
    """The text of one file of the skill the user runs, by its path in the
    plugin. `text` is null for a binary or very large file."""
    # A short session: the file store read holds no database connection.
    with get_session_with_current_tenant() as db_session:
        skill = _visible_skill(plugin_id, user, db_session)
        if isinstance(skill, BuiltInSkillDefinition):
            return SkillFileResponse(text=read_builtin_skill_file(skill, path))
        version_id = get_version_user_runs(skill.id, user.id, db_session)
        if version_id is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
        stored = get_stored_version_content(version_id, db_session)
    return SkillFileResponse(
        text=read_stored_bundle_text(read_version_bundle(version_id, stored), path)
    )


@plugin_router.post("/skill-bundle")
def create_custom_skill(
    bundle: UploadFile = File(...),
    auto_enable: Annotated[bool, Form()] = True,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    file_store = get_default_file_store()
    with ingested_skill_bundle(
        read_bundle_file(bundle.file, filename=bundle.filename),
        bundle.filename,
        file_store,
    ) as ingested:
        skill = create_custom_skill__no_commit(ingested, user, db_session)
        if auto_enable:
            enable_new_skill__no_commit(skill.id, user.id, db_session)
        db_session.commit()

    return skill_response_for_user(
        skill,
        user,
        db_session,
        include_share_details=True,
    )


@plugin_router.post("/skill-bundles")
def create_custom_skills_batch(
    bundles: Annotated[list[UploadFile], File()],
    auto_enable: Annotated[bool, Form()] = True,
    sharing: Annotated[str | None, Form()] = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> GitHubSkillsImportResponse:
    if not 1 <= len(bundles) <= GITHUB_SKILL_MAX_COUNT:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Upload between 1 and {GITHUB_SKILL_MAX_COUNT} skill bundles.",
        )
    share_request = _parse_skill_sharing(sharing)
    sources = [
        _BundleSource(
            path=bundle.filename or SKILL_MD_NAME,
            name=bundle.filename or SKILL_MD_NAME,
            ingest=lambda file_store, bundle=bundle: ingest_skill_bundle(
                read_bundle_file(bundle.file, filename=bundle.filename),
                bundle.filename,
                file_store,
            ),
        )
        for bundle in bundles
    ]
    return _import_skill_bundles(
        sources,
        [],
        share_request.to_change() if share_request is not None else None,
        auto_enable,
        user,
        db_session,
    )


def _read_plugin_upload(upload: UploadFile) -> PluginBundle:
    if not (upload.filename or "").lower().endswith(".zip"):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Upload a plugin as a .zip file.")
    return read_plugin_bundle(read_bundle_file(upload.file, filename=upload.filename))


def _bound_upload_target(
    plugin_id: UUID, name: str, user: User, db_session: Session
) -> Plugin:
    plugin = fetch_editable_skill(
        plugin_id, user=user, db_session=db_session, any_plugin=True
    )
    if plugin is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Plugin not found.")
    refuse_if_synced(plugin)
    version_id = plugin.current_version_id
    manifest = (
        get_versions_manifests([version_id], db_session).get(version_id)
        if version_id is not None
        else None
    )
    if name not in {plugin.name, manifest.name if manifest is not None else None}:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"This file holds the plugin {name}, not {plugin.name}. "
            f"Upload a file of {plugin.name}.",
        )
    return plugin


def _requested_name(name: str | None) -> str | None:
    if name is None:
        return None
    if (error := name_error(name, f"name '{name}'")) is not None:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, error)
    return name


def _upload_target(
    bundle: PluginBundle,
    save_as_new: bool,
    plugin_id: UUID | None,
    new_name: str | None,
    user: User,
    db_session: Session,
) -> PluginUploadTarget:
    """``plugin_id`` binds the upload to that plugin: a new version of it.
    Without it, the manifest name picks the plugin (``find_upload_target``).
    ``new_name`` names a new plugin. A new version keeps the plugin name."""
    name = bundle.manifest.name
    if save_as_new:
        target = None
    elif plugin_id is not None:
        target = _bound_upload_target(plugin_id, name, user, db_session)
    else:
        target = find_upload_target(name, user, db_session)
    if target is not None:
        return PluginUploadTarget(
            kind="new_version",
            plugin_id=target.id,
            plugin_name=target.name,
            version_number=next_version_number(target.id, db_session),
        )
    name = new_name or bundle.manifest.name
    uploads_id = get_user_uploads_id(user.id, db_session)
    return PluginUploadTarget(
        kind="new_plugin",
        plugin_id=None,
        plugin_name=name,
        version_number=1,
        name_taken=uploads_id is not None
        and plugin_name_taken(uploads_id, name, db_session),
    )


@plugin_router.post("/upload/inspect")
def inspect_plugin_upload(
    bundle: UploadFile = File(...),
    save_as_new: Annotated[bool, Form()] = False,
    plugin_id: Annotated[UUID | None, Form()] = None,
    name: Annotated[str | None, Form()] = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PluginUploadPreview:
    new_name = _requested_name(name)
    plugin_bundle = _read_plugin_upload(bundle)
    target = _upload_target(
        plugin_bundle, save_as_new, plugin_id, new_name, user, db_session
    )
    current_version = (
        unchanged_current_version(
            target.plugin_id,
            compute_bundle_manifest(plugin_bundle.content),
            compute_bundle_sha256(plugin_bundle.content),
            [skill.content.path for skill in plugin_bundle.skills],
            db_session,
        )
        if target.plugin_id is not None
        else None
    )
    if current_version is not None:
        target = target.model_copy(
            update={"version_number": current_version.version_number}
        )
    return PluginUploadPreview(
        manifest=plugin_bundle.manifest,
        skills=[
            PluginUploadSkill(
                path=skill.content.path,
                name=skill.content.name,
                description=skill.content.description,
                warnings=skill.warnings,
            )
            for skill in plugin_bundle.skills
        ],
        needs=member_need_views(
            plugin_bundle.needs,
            list_member_integrations(user, db_session, each_integration=True),
            can_set_up_integrations(user),
            can_add_own_integrations(user),
        ),
        hooks=plugin_bundle.hooks,
        warnings=plugin_bundle.warnings,
        target=target,
        will_enable=(
            skill_enabled_for_user(target.plugin_id, user, db_session)
            if target.plugin_id is not None
            else True
        ),
        unchanged=current_version is not None,
    )


@plugin_router.post("/upload")
def save_plugin_upload(
    bundle: UploadFile = File(...),
    save_as_new: Annotated[bool, Form()] = False,
    auto_enable: Annotated[bool, Form()] = True,
    plugin_id: Annotated[UUID | None, Form()] = None,
    name: Annotated[str | None, Form()] = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> PluginUploadResponse:
    new_name = _requested_name(name)
    plugin_bundle = _read_plugin_upload(bundle)
    file_store = get_default_file_store()
    added = True
    with stored_plugin_bundle(plugin_bundle, file_store) as content:
        # Two uploads of one new name at the same time make one plugin with
        # two versions: the second one finds the first under the lock.
        lock_user_skill_preferences(user.id, db_session)
        target = _upload_target(
            plugin_bundle, save_as_new, plugin_id, new_name, user, db_session
        )
        if target.plugin_id is not None:
            plugin, version, added = add_uploaded_plugin_version__no_commit(
                target.plugin_id, content, user, db_session
            )
            target = target.model_copy(
                update={"version_number": version.version_number}
            )
            enabled = skill_enabled_for_user(plugin.id, user, db_session)
        else:
            plugin = create_uploaded_plugin__no_commit(
                content, auto_enable, user, db_session, target.plugin_name
            )
            enabled = auto_enable
        if added and enabled:
            _turn_on_needs__no_commit([plugin.id], user, db_session)
        db_session.commit()
    if not added:
        delete_bundle_blob(file_store, content.bundle_file_id)

    db_session.expire(plugin)
    return PluginUploadResponse(
        target=target,
        plugin=skill_response_for_user(
            plugin,
            user,
            db_session,
            include_share_details=True,
            include_plugin_detail=True,
        ),
        enabled=enabled,
        unchanged=not added,
    )


@plugin_router.post("/editor")
def create_custom_skill_from_editor(
    name: Annotated[str, Form(min_length=1)],
    description: Annotated[str, Form(min_length=1)],
    instructions_markdown: Annotated[str, Form(min_length=1)],
    upload: Annotated[UploadFile | None, File()] = None,
    auto_enable: Annotated[bool, Form()] = True,
    sharing: Annotated[str | None, Form()] = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillEditableDetailResponse:
    share_request = _parse_skill_sharing(sharing)

    try:
        create_request = SkillCreateRequest(
            name=name,
            description=description,
            instructions_markdown=instructions_markdown,
        )
    except ValidationError as exc:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Skill name, description, and instructions cannot be empty.",
        ) from exc
    bundle_bytes = build_single_file_bundle(
        SKILL_MD_NAME,
        build_skill_md(
            name=create_request.name,
            description=create_request.description,
            instructions_markdown=create_request.instructions_markdown,
        ).encode("utf-8"),
    )
    canonical_name = create_request.name
    if upload is not None:
        bundle_bytes = update_custom_bundle_files(
            bundle_bytes,
            read_bundle_file(upload.file, filename=upload.filename),
            filename=upload.filename,
        )
    bundle_bytes = rewrite_custom_bundle_skill_md(
        bundle_bytes,
        canonical_name=canonical_name,
        description=create_request.description,
        instructions_markdown=create_request.instructions_markdown,
    )
    file_store = get_default_file_store()
    with ingested_skill_bundle(
        bundle_bytes,
        f"{canonical_name}.zip",
        file_store,
        expected_name=canonical_name,
    ) as ingested:
        skill = create_custom_skill__no_commit(
            ingested,
            user,
            db_session,
            change=share_request.to_change() if share_request is not None else None,
        )
        if auto_enable:
            enable_new_skill__no_commit(skill.id, user.id, db_session)
        db_session.commit()

    return _editable_skill_response(skill, user, db_session)


@plugin_router.get("/{plugin_id}/edit")
def fetch_custom_skill_for_edit(
    plugin_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillEditableDetailResponse:
    skill = _editable_skill(plugin_id, user, db_session)

    return _editable_skill_response(skill, user, db_session)


@plugin_router.post("/skill-bundle/inspect")
def inspect_custom_skill_bundle_upload(
    upload: UploadFile = File(...),
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),  # noqa: ARG001
) -> SkillBundleInspectResponse:
    if not upload.filename:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "upload is missing a filename")

    upload_bytes = read_bundle_file(upload.file, filename=upload.filename)
    if upload.filename.lower() == SKILL_MD_NAME.lower():
        upload_bytes = build_single_file_bundle(SKILL_MD_NAME, upload_bytes)
    elif not upload.filename.lower().endswith(".zip"):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "upload must be SKILL.md or a ZIP containing SKILL.md",
        )

    normalized = normalize_custom_bundle(upload_bytes)
    with open_bundle_zip(normalized.content) as bundle_zip:
        raw_skill_md = bundle_zip.read(SKILL_MD_NAME)
    check_skill_md_size(raw_skill_md)
    document = parse_skill_document(
        raw_skill_md,
        directory_name=normalized.source_directory,
    )
    contents = inspect_custom_bundle(normalized.content)
    return SkillBundleInspectResponse(
        name=document.metadata.name,
        description=document.metadata.description,
        instructions_markdown=contents.instructions_markdown,
        files=contents.files,
    )


def _visible_skill(skill_id: UUID, user: User, db_session: Session) -> StoredSkill:
    skill = fetch_skill(skill_id, user=user, db_session=db_session)
    if skill is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
    return skill


def _visible_plugin(plugin_id: UUID, user: User, db_session: Session) -> Plugin:
    """A custom skill or plugin that the user can view, for the version reads.
    A built-in has no versions."""
    skill = _visible_skill(plugin_id, user, db_session)
    if not isinstance(skill, Plugin):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
    return skill


def _versions_user_reads(
    skill: Plugin, user: User, db_session: Session
) -> tuple[list[tuple[PluginVersion, bool, VersionReviewStatus]], UUID | None]:
    """The versions the user may read, newest first, and the version they
    run. An editor reads every version. Anyone else reads the version they
    run and the earlier versions, except a version that waits for review or
    that an admin denied."""
    versions = list_plugin_versions(skill.id, db_session)
    runs_version_id = get_version_user_runs(skill.id, user.id, db_session)
    if (
        fetch_editable_skill(
            skill.id, db_session=db_session, user=user, any_plugin=True
        )
        is not None
    ):
        return versions, runs_version_id
    runs_number = next(
        (
            version.version_number
            for version, _, _ in versions
            if version.id == runs_version_id
        ),
        None,
    )
    if runs_number is None:
        return [], runs_version_id
    return [
        (version, is_current, review_status)
        for version, is_current, review_status in versions
        if version.id == runs_version_id
        or (
            version.version_number < runs_number
            and review_status not in ("pending", "denied")
        )
    ], runs_version_id


def _version_user_reads(
    skill: Plugin, version_id: UUID, user: User, db_session: Session
) -> PluginVersion:
    """One version that ``_versions_user_reads`` gives. Any other version is
    not found, as a version of another skill."""
    versions, _ = _versions_user_reads(skill, user, db_session)
    version = next(
        (version for version, _, _ in versions if version.id == version_id), None
    )
    if version is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill version not found.")
    return version


def _editable_skill(
    skill_id: UUID,
    user: User,
    db_session: Session,
    *,
    lock_for_update: bool = False,
    any_plugin: bool = False,
) -> Plugin:
    """``any_plugin`` as in ``fetch_editable_skill``. Without it, a plugin
    synced from GitHub is refused with 400 instead of 404."""
    skill = fetch_editable_skill(
        skill_id,
        user=user,
        db_session=db_session,
        lock_for_update=lock_for_update,
        any_plugin=True,
    )
    if skill is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
    if not any_plugin:
        refuse_if_synced(skill)
        if not version_is_skill(skill.current_version_id, db_session):
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
    return skill


@plugin_router.get("/{plugin_id}/versions")
def list_custom_skill_versions(
    plugin_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[SkillVersionResponse]:
    """The versions the user may read, newest first: every version for an
    editor; for anyone else, the version they run and the earlier ones."""
    skill = _visible_plugin(plugin_id, user, db_session)
    versions, runs_version_id = _versions_user_reads(skill, user, db_session)
    return [
        SkillVersionResponse(
            id=version.id,
            version_number=version.version_number,
            created_at=version.created_at,
            created_by_email=version.created_by_email,
            is_current=is_current,
            user_runs=version.id == runs_version_id,
            review_status=review_status,
            manifest_version=(
                PluginManifest.model_validate(version.manifest).version
                if version.manifest is not None
                else None
            ),
        )
        for version, is_current, review_status in versions
    ]


@plugin_router.get("/{plugin_id}/activity")
def list_plugin_activity_events(
    plugin_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[PluginActivityEvent]:
    """The saved versions, publish requests and decisions, newest first. Only
    an organization-wide plugin manager sees who made a decision."""
    skill = _editable_skill(plugin_id, user, db_session, any_plugin=True)
    return list_plugin_activity(
        skill.id,
        db_session,
        with_deciders=has_global_permission(user, Permission.MANAGE_PLUGINS),
    )


@plugin_router.get("/{plugin_id}/versions/{version_id}")
def preview_custom_skill_version(
    plugin_id: UUID,
    version_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillVersionPreviewResponse:
    skill = _visible_plugin(plugin_id, user, db_session)
    _version_user_reads(skill, version_id, user, db_session)
    if not version_is_skill(version_id, db_session):
        detail = plugin_version_detail(
            version_id,
            needs_of_versions(user, [version_id], db_session).get(version_id, []),
            db_session,
        )
        return SkillVersionPreviewResponse(
            description=(
                detail.manifest.description or "" if detail.manifest is not None else ""
            ),
            instructions_markdown="",
            files=_version_files(version_id, db_session),
            plugin=detail,
        )
    stored = get_stored_version_content(version_id, db_session)
    contents = read_version_contents(version_id, db_session)
    return SkillVersionPreviewResponse(
        description=stored.description or "",
        instructions_markdown=contents.instructions_markdown,
        files=contents.files,
    )


@plugin_router.get("/{plugin_id}/versions/{version_id}/changes")
def diff_custom_skill_version(
    plugin_id: UUID,
    version_id: UUID,
    base_version_id: UUID | None = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[FileChange]:
    """The files a version adds, removes or modifies from `base_version_id`,
    a version of the same skill. Left out, the base is the published version."""
    skill = _editable_skill(plugin_id, user, db_session, any_plugin=True)
    get_plugin_version(skill.id, version_id, db_session)
    if base_version_id is not None:
        get_plugin_version(skill.id, base_version_id, db_session)
    base_id = base_version_id or skill.published_version_id
    if base_id is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "The skill has no published version.")
    return diff_file_manifests(
        read_version_manifest(base_id, db_session),
        read_version_manifest(version_id, db_session),
    )


@plugin_router.get("/{plugin_id}/versions/{version_id}/file")
def read_custom_skill_version_file(
    plugin_id: UUID,
    version_id: UUID,
    path: str,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> SkillVersionFileResponse:
    """The text of one file of a version, and the published version's text
    at the same path when it differs, for the client to diff."""
    # A short session: the file store reads hold no database connection.
    with get_session_with_current_tenant() as db_session:
        skill = _visible_plugin(plugin_id, user, db_session)
        _version_user_reads(skill, version_id, user, db_session)
        published_id = skill.published_version_id
        stored = {
            version: get_stored_version_content(version, db_session)
            for version in (version_id, published_id)
            if version is not None
        }

    def text(version: UUID) -> str | None:
        return read_stored_bundle_text(
            read_version_bundle(version, stored[version]), path
        )

    new = text(version_id)
    old = None
    if new is not None and published_id not in (None, version_id):
        try:
            old = text(published_id)
        except OnyxError as exc:
            if exc.error_code != OnyxErrorCode.NOT_FOUND:
                raise
    return SkillVersionFileResponse(
        text=new, published_text=old if old != new else None
    )


@plugin_router.get("/{plugin_id}/versions/{version_id}/bundle")
def download_custom_skill_version(
    plugin_id: UUID,
    version_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
) -> Response:
    """The stored ZIP of one version, for anyone who can view the skill."""
    # A short session: the file store read holds no database connection.
    with get_session_with_current_tenant() as db_session:
        skill = _visible_plugin(plugin_id, user, db_session)
        version = _version_user_reads(skill, version_id, user, db_session)
        file_name = f"{skill.name}-v{version.version_number}.zip"
        stored = get_stored_version_content(version_id, db_session)
    return Response(
        content=read_version_bundle(version_id, stored),
        media_type="application/zip",
        headers={
            "Content-Disposition": build_content_disposition("attachment", file_name)
        },
    )


@plugin_router.post("/{plugin_id}/versions/{version_id}/restore")
def restore_custom_skill_version(
    plugin_id: UUID,
    version_id: UUID,
    request: SkillVersionRestoreRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillEditableDetailResponse:
    """Copy an old version's files into a new version. Content equal to the
    current version adds no version."""
    skill = _editable_skill(plugin_id, user, db_session, any_plugin=True)
    get_plugin_version(skill.id, version_id, db_session)
    stored = get_stored_version_content(version_id, db_session)
    if not version_is_skill(version_id, db_session):
        return _restore_plugin_version(
            skill, stored.bundle_file_id, request.base_version_id, user, db_session
        )
    return _replace_skill_bundle_from_editor(
        skill,
        read_version_bundle(version_id, stored),
        request.base_version_id,
        user,
        db_session,
    )


def _restore_plugin_version(
    plugin: Plugin,
    bundle_file_id: str | None,
    base_version_id: UUID,
    user: User,
    db_session: Session,
) -> SkillEditableDetailResponse:
    file_store = get_default_file_store()
    bundle = read_plugin_bundle(
        read_skill_bundle_blob(bundle_file_id, plugin.name, file_store), stored=True
    )
    with stored_plugin_bundle(bundle, file_store) as content:
        version = restore_plugin_version__no_commit(
            plugin.id, content, base_version_id, user, db_session
        )
        created_version_id = version.id if version is not None else None
        db_session.commit()

    if created_version_id is None:
        delete_bundle_blob(file_store, content.bundle_file_id)
        return _editable_skill_response(plugin, user, db_session, base_version_id)
    db_session.expire(plugin)
    return _editable_skill_response(plugin, user, db_session, created_version_id)


@plugin_router.post("/{plugin_id}/publish")
def publish_current_user_skill(
    plugin_id: UUID,
    request: SkillPublishRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    """Publish the current version: to the organization for a private skill,
    as a publish update for a published one. The Publishing setting can make
    this a review request or refuse it."""
    skill = _editable_skill(
        plugin_id, user, db_session, lock_for_update=True, any_plugin=True
    )
    publish_skill__no_commit(skill, request.base_version_id, user, db_session)
    db_session.commit()
    db_session.expire(skill)
    return skill_response_for_user(skill, user, db_session, include_share_details=True)


@plugin_router.post("/{plugin_id}/versions/{version_id}/approve")
def approve_skill_review(
    plugin_id: UUID,
    version_id: UUID,
    user: User = Depends(require_permission(Permission.MANAGE_PLUGINS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    skill = _editable_skill(
        plugin_id, user, db_session, lock_for_update=True, any_plugin=True
    )
    approve_skill_review__no_commit(skill, version_id, user, db_session)
    db_session.commit()
    db_session.expire(skill)
    return skill_response_for_user(skill, user, db_session, include_share_details=True)


@plugin_router.post("/{plugin_id}/versions/{version_id}/deny")
def deny_skill_review(
    plugin_id: UUID,
    version_id: UUID,
    request: SkillReviewDenyRequest | None = None,
    user: User = Depends(require_permission(Permission.MANAGE_PLUGINS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    skill = _editable_skill(
        plugin_id, user, db_session, lock_for_update=True, any_plugin=True
    )
    deny_skill_review__no_commit(
        skill,
        version_id,
        user,
        request.reason if request is not None else None,
        db_session,
    )
    db_session.commit()
    return skill_response_for_user(skill, user, db_session, include_share_details=True)


@plugin_router.put("/{plugin_id}/bundle")
def replace_current_user_skill_bundle(
    plugin_id: UUID,
    bundle: UploadFile = File(...),
    base_version_id: Annotated[UUID | None, Form()] = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    skill = _editable_skill(plugin_id, user, db_session)

    file_store = get_default_file_store()
    with ingested_skill_bundle(
        read_bundle_file(bundle.file, filename=bundle.filename),
        bundle.filename,
        file_store,
        expected_name=_skill_name(skill, db_session),
        public_name=skill.name,
    ) as ingested:
        replace_skill_bundle(
            skill=skill,
            ingested=ingested,
            base_version_id=base_version_id,
            user=user,
            skip_if_unchanged=False,
            db_session=db_session,
        )
        db_session.commit()

    db_session.expire(skill)
    return skill_response_for_user(
        skill,
        user,
        db_session,
        include_share_details=True,
    )


@plugin_router.post("/{plugin_id}/files")
def upload_current_user_skill_files(
    plugin_id: UUID,
    upload: UploadFile = File(...),
    base_version_id: Annotated[UUID | None, Form()] = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillEditableDetailResponse:
    skill = _editable_skill(plugin_id, user, db_session)

    updated_bundle_bytes = update_custom_bundle_files(
        lambda: _bundle_to_edit(skill, user, db_session),
        read_bundle_file(upload.file, filename=upload.filename),
        filename=upload.filename,
    )
    return _replace_skill_bundle_from_editor(
        skill, updated_bundle_bytes, base_version_id, user, db_session
    )


@plugin_router.delete("/{plugin_id}/files")
def remove_current_user_skill_file(
    plugin_id: UUID,
    path: str,
    base_version_id: Annotated[UUID | None, Query()] = None,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillEditableDetailResponse:
    skill = _editable_skill(plugin_id, user, db_session)
    if not path:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "Skill file path cannot be empty")

    updated_bundle_bytes = update_custom_bundle_files(
        _bundle_to_edit(skill, user, db_session),
        remove_path=path,
    )
    return _replace_skill_bundle_from_editor(
        skill, updated_bundle_bytes, base_version_id, user, db_session
    )


@plugin_router.patch("/{plugin_id}")
def patch_current_user_skill(
    plugin_id: UUID,
    patch_req: SkillPatchRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    skill = _editable_skill(plugin_id, user, db_session)
    if "public_permission" in patch_req.model_fields_set:
        ensure_can_edit_org_visibility(skill, user)
    if not (patch_req.has_details_update or patch_req.has_db_field_update):
        return skill_response_for_user(
            skill,
            user,
            db_session,
            include_share_details=True,
        )

    file_store = get_default_file_store() if patch_req.has_details_update else None
    new_bundle_file_id: str | None = None
    files_changed = False
    shown_version_id: UUID | None = None

    try:
        if file_store is not None:
            old_bundle_bytes = _bundle_to_edit(skill, user, db_session)
            stored = get_stored_version_content(skill.current_version_id, db_session)
            name = stored.name
            if name is None:
                raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
            description = (
                patch_req.description
                if patch_req.description is not None
                else stored.description or ""
            )
            instructions_markdown = patch_req.instructions_markdown
            if instructions_markdown is None:
                instructions_markdown = read_custom_bundle_instructions(
                    old_bundle_bytes
                )
            new_bundle_bytes = rewrite_custom_bundle_skill_md(
                old_bundle_bytes,
                canonical_name=name,
                description=description,
                instructions_markdown=instructions_markdown,
            )
            ingested = ingest_skill_bundle(
                new_bundle_bytes,
                f"{name}.zip",
                file_store,
                expected_name=name,
                upload_limits=False,
            )
            new_bundle_file_id = ingested.bundle_file_id
            created = replace_skill_bundle(
                skill=skill,
                ingested=ingested,
                base_version_id=patch_req.base_version_id,
                user=user,
                skip_if_unchanged=True,
                previous_manifest=lambda: compute_bundle_manifest(old_bundle_bytes),
                db_session=db_session,
            )
            files_changed = created is not None
            # The response names the version this save made, so a chained
            # edit cannot adopt a newer save by someone else.
            shown_version_id = (
                created.id if created is not None else patch_req.base_version_id
            )

        if patch_req.has_db_field_update:
            share_skill__no_commit(
                skill,
                SkillSharingChange(
                    public_permission=patch_req.public_permission,
                    set_public_permission=True,
                ),
                user,
                db_session,
            )

        db_session.commit()
    except Exception:
        if file_store is not None and new_bundle_file_id is not None:
            delete_bundle_blob(file_store, new_bundle_file_id)
        raise

    if file_store is not None and new_bundle_file_id is not None and not files_changed:
        delete_bundle_blob(file_store, new_bundle_file_id)

    db_session.expire(skill)
    return skill_response_for_user(
        skill,
        user,
        db_session,
        include_share_details=True,
        shown_version_id=shown_version_id,
    )


@plugin_router.get("/{plugin_id}/share")
def fetch_custom_skill_sharing(
    plugin_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    skill = _editable_skill(plugin_id, user, db_session, any_plugin=True)
    return skill_response_for_user(skill, user, db_session, include_share_details=True)


@plugin_router.patch("/{plugin_id}/share")
def share_current_user_skill(
    plugin_id: UUID,
    share_req: SkillShareRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    skill = _editable_skill(
        plugin_id, user, db_session, lock_for_update=True, any_plugin=True
    )
    if (
        share_req.user_shares is None
        and share_req.group_shares is None
        and share_req.group_settings is None
        and "installation_policy" not in share_req.model_fields_set
        and "public_permission" not in share_req.model_fields_set
    ):
        return skill_response_for_user(
            skill,
            user,
            db_session,
            include_share_details=True,
        )

    share_skill__no_commit(skill, share_req.to_change(), user, db_session)
    db_session.commit()
    db_session.expire(skill)
    return skill_response_for_user(
        skill,
        user,
        db_session,
        include_share_details=True,
    )


@plugin_router.post("/{plugin_id}/transfer-ownership")
def transfer_current_user_skill_ownership(
    plugin_id: UUID,
    transfer_req: TransferSkillOwnershipRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> SkillResponse:
    visible = fetch_skill(plugin_id, user=user, db_session=db_session)
    if visible is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
    if isinstance(visible, BuiltInSkillDefinition):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"Skill '{visible.name}' is a built-in and cannot change ownership.",
        )
    skill = lock_plugin(visible.id, db_session)
    if skill is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")

    author = (
        fetch_user_by_id(db_session, skill.author_user_id)
        if skill.author_user_id is not None
        else None
    )
    ownership_vacant = author is None or not author.is_active
    if skill.author_user_id != user.id and not (
        has_global_permission(user, Permission.MANAGE_PLUGINS) and ownership_vacant
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only the owner can transfer ownership of this skill.",
        )

    target = fetch_new_skill_owner(transfer_req.new_owner_user_id, db_session)
    if target.id == skill.author_user_id:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "This user already owns the skill.",
        )
    # The previous owner keeps an EDITOR share, which Sharing off forbids.
    if not has_global_permission(user, Permission.MANAGE_PLUGINS):
        check_sharing_allowed()

    transfer_skill_ownership(
        skill=skill,
        new_owner_user_id=target.id,
        db_session=db_session,
        name=_requested_name(transfer_req.name),
    )

    db_session.commit()
    db_session.expire(skill)
    return skill_response_for_user(
        skill,
        user,
        db_session,
        include_share_details=True,
    )


@plugin_router.delete("/{plugin_id}")
def delete_current_user_skill(
    plugin_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    skill = _editable_skill(
        plugin_id, user, db_session, lock_for_update=True, any_plugin=True
    )

    file_ids = delete_skill_for_user__no_commit(skill, user, db_session)
    db_session.commit()

    delete_files_best_effort(file_ids, context=_BUNDLE_CLEANUP)
