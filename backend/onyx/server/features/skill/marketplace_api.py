"""Every route authorizes before any GitHub call."""

import secrets
from datetime import datetime, timedelta, timezone
from time import monotonic
from typing import Final
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from onyx.auth.permissions import (
    has_global_permission,
    require_permission,
    token_allows,
)
from onyx.db.engine.sql_engine import (
    get_session,
    get_session_with_current_tenant,
    is_valid_schema_name,
)
from onyx.db.engine.tenant_utils import is_workspace_id, tenant_schema_exists
from onyx.db.enums import Permission, PluginInstallationPolicy
from onyx.db.marketplace import (
    create_github_marketplace__no_commit,
    delete_github_marketplace__no_commit,
    get_github_marketplace,
    list_github_marketplaces,
    list_marketplace_plugins,
    replace_marketplace_login__no_commit,
    set_marketplace_webhook__no_commit,
    source_added_for,
)
from onyx.db.models import Marketplace, User
from onyx.db.plugin import assert_can_create_plugins, set_marketplace_default__no_commit
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.staging import delete_files_best_effort
from onyx.integrations.github_auth import github_authorization_for
from onyx.integrations.plugin_needs import (
    can_add_own_integrations,
    can_set_up_integrations,
    member_need_views,
)
from onyx.integrations.service import list_member_integrations
from onyx.server.features.skill.marketplace_models import (
    MarketplaceCreateRequest,
    MarketplaceDefaultAccessRequest,
    MarketplaceDetail,
    MarketplaceEntryView,
    MarketplaceList,
    MarketplacePluginView,
    MarketplacePreviewEntry,
    MarketplacePreviewResponse,
    MarketplacePreviewSkill,
    MarketplaceScope,
    MarketplaceSourceRequest,
    MarketplaceSummary,
    SyncOnPush,
)
from onyx.server.models import MinimalUserSnapshot
from onyx.server.utils import read_bounded_body
from onyx.skills.marketplace.compare import entry_result
from onyx.skills.marketplace.models import (
    CompleteMarketplace,
    FailedMarketplace,
    GitHubMarketplaceConfig,
    LocalPlugin,
    MarketplaceEntryResult,
    MarketplaceEntryStatus,
    ReadBudget,
    ReadyPlugin,
    RemotePlugin,
)
from onyx.skills.marketplace.provider import (
    GitHubMarketplaceAdapter,
    marketplace_config,
)
from onyx.skills.marketplace.push_webhook import (
    PUSH_MAX_BODY_BYTES,
    push_hook_cleanup,
    push_matches_ref,
    push_webhook_url,
    signature_valid,
)
from onyx.skills.marketplace.reader import build_entries, read_marketplace_archive
from onyx.skills.marketplace.sync import (
    marketplace_syncing,
    request_marketplace_sync,
)
from onyx.skills.models import PluginNeed
from onyx.utils.github import (
    GitHubHookCleanup,
    GitHubRevision,
    GitHubSource,
    github_default_branch,
    ping_github_hook,
    resolve_github_revision,
    save_github_push_hook,
)
from onyx.utils.variable_functionality import fetch_ee_implementation_or_noop
from shared_configs.configs import MULTI_TENANT, POSTGRES_DEFAULT_SCHEMA
from shared_configs.contextvars import (
    CURRENT_TENANT_ID_CONTEXTVAR,
    get_current_tenant_id,
)

router = APIRouter(prefix="/marketplaces")

_MARKETPLACE_CLEANUP = "marketplace delete cleanup"
_PING_WAIT: Final = timedelta(minutes=1)
# A catalog of many large local entries cannot hold a request for long; the
# sync reads the entries past this.
PREVIEW_BUDGET: Final = ReadBudget(max_bytes=64 * 1024 * 1024, seconds=20)


def _is_manager(user: User, http_request: Request) -> bool:
    """An organization-wide plugin manager whose token also allows it."""
    return has_global_permission(user, Permission.MANAGE_PLUGINS) and token_allows(
        http_request, Permission.MANAGE_PLUGINS
    )


def _authorize_scope(scope: MarketplaceScope, manager: bool) -> None:
    if scope == MarketplaceScope.COMPANY and not manager:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only an organization-wide plugin manager can add a company marketplace.",
        )


def _authorized_marketplace(
    marketplace_id: UUID,
    user: User,
    manager: bool,
    db_session: Session,
    *,
    read_only: bool = False,
) -> Marketplace:
    marketplace = get_github_marketplace(marketplace_id, db_session)
    if marketplace is None or (
        marketplace.owner_user_id is not None and marketplace.owner_user_id != user.id
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Marketplace not found.")
    if marketplace.owner_user_id is None and not read_only and not manager:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "Only an organization-wide plugin manager can manage a company marketplace.",
        )
    return marketplace


def _summary(
    marketplace: Marketplace,
    plugin_count: int,
    login_email: str | None,
    manager: bool,
) -> MarketplaceSummary:
    config = marketplace_config(marketplace)
    return MarketplaceSummary(
        id=marketplace.id,
        name=marketplace.name,
        scope=(
            MarketplaceScope.COMPANY
            if marketplace.owner_user_id is None
            else MarketplaceScope.PERSONAL
        ),
        repository=config.repository,
        folder=config.folder,
        ref=config.ref,
        default_installation_policy=(
            marketplace.default_installation_policy
            if marketplace.owner_user_id is None
            else None
        ),
        can_manage=marketplace.owner_user_id is not None or manager,
        login_user=(
            MinimalUserSnapshot(id=marketplace.login_user_id, email=login_email)
            if marketplace.login_user_id is not None and login_email is not None
            else None
        ),
        plugin_count=plugin_count,
        last_synced_at=marketplace.last_synced_at,
        last_synced_revision=marketplace.last_synced_revision,
        last_error=marketplace.last_error,
        syncing=marketplace_syncing(marketplace.id),
        sync_on_push=_sync_on_push(marketplace),
        created_at=marketplace.created_at,
    )


def _detail(
    marketplace: Marketplace, manager: bool, db_session: Session
) -> MarketplaceDetail:
    plugins = {
        plugin.name: plugin
        for plugin in list_marketplace_plugins(marketplace.id, db_session)
    }
    entries = [
        MarketplaceEntryResult.from_stored(item)
        for item in marketplace.last_sync_result or []
    ]
    login = (
        fetch_user_by_id(db_session, marketplace.login_user_id)
        if marketplace.login_user_id is not None
        else None
    )
    return MarketplaceDetail(
        **_summary(
            marketplace,
            len(plugins),
            login.email if login is not None else None,
            manager,
        ).model_dump(),
        login_has_github=marketplace.login_user_id is not None
        and github_authorization_for(marketplace.login_user_id, db_session) is not None,
        entries=[
            MarketplaceEntryView(
                key=entry.key,
                path=entry.path,
                status=entry.status,
                reason=entry.reason,
                reason_code=entry.reason_code,
                unused_parts=entry.unused_parts,
                plugin_id=plugins[entry.key].id if entry.key in plugins else None,
            )
            for entry in entries
        ],
        plugins=[
            MarketplacePluginView(id=plugin.id, name=plugin.name)
            for plugin in sorted(plugins.values(), key=lambda plugin: plugin.name)
        ],
    )


def _request_sync(
    marketplace_id: UUID, background_tasks: BackgroundTasks, db_session: Session
) -> None:
    db_session.commit()
    request_marketplace_sync(marketplace_id, background_tasks)


def _sync_on_push(marketplace: Marketplace) -> SyncOnPush:
    """GitHub pings a new webhook at once, so a webhook that no delivery has
    reached after _PING_WAIT points at a URL that GitHub cannot reach."""
    if marketplace.webhook_id is None:
        return SyncOnPush.OFF
    if marketplace.webhook_reached_at is not None:
        return SyncOnPush.ON
    created = marketplace.webhook_created_at
    if created is not None and datetime.now(timezone.utc) - created < _PING_WAIT:
        return SyncOnPush.WAITING
    return SyncOnPush.UNREACHABLE


def _add_push_webhook(marketplace_id: UUID, db_session: Session) -> None:
    """Best effort: GitHub lets only a repository admin add a webhook, and
    the timed sync keeps a marketplace without one current. An old webhook is
    updated, or made again when it is gone from GitHub; when GitHub refuses
    both, the old one stays."""
    marketplace = get_github_marketplace(marketplace_id, db_session)
    if marketplace is None or marketplace.login_user_id is None:
        return
    config = marketplace_config(marketplace)
    repository = GitHubSource(owner=config.owner, repo=config.repo)
    login_user_id = marketplace.login_user_id
    authorization = github_authorization_for(login_user_id, db_session)
    old_id = marketplace.webhook_id
    # Kept, so a push that arrives during an update has a valid signature.
    secret = (
        marketplace.webhook_secret.get_value(apply_mask=False)
        if marketplace.webhook_secret is not None
        else secrets.token_urlsafe(32)
    )
    # End the read transaction before the GitHub calls.
    db_session.commit()
    if authorization is None:
        return
    url = push_webhook_url(get_current_tenant_id(), marketplace_id)
    hook_id = save_github_push_hook(
        repository, authorization, url=url, secret=secret, hook_id=old_id
    )
    if hook_id is None:
        return
    saved = False
    try:
        if set_marketplace_webhook__no_commit(
            marketplace_id, hook_id, secret, login_user_id, db_session, replaces=old_id
        ):
            db_session.commit()
            saved = True
    finally:
        if not saved:
            db_session.rollback()
            if hook_id != old_id:
                GitHubHookCleanup(
                    source=repository, hook_id=hook_id, authorizations=[authorization]
                ).delete()
    if saved:
        # GitHub's own ping can arrive before the commit above and get a 404.
        ping_github_hook(repository, authorization, hook_id)


def _source_config(
    request: MarketplaceSourceRequest, authorization: str | None
) -> tuple[GitHubMarketplaceConfig, str]:
    """The source, and the repository's default branch. A ref that names the
    default branch is stored as no ref, so that ``owner/repo`` and
    ``.../tree/main`` are one source."""

    def resolve(source: GitHubSource) -> GitHubRevision:
        return resolve_github_revision(source, authorization)

    config = request.to_config(resolve)
    default_branch = github_default_branch(
        GitHubSource(owner=config.owner, repo=config.repo), authorization
    )
    if config.ref and config.ref == default_branch:
        config = config.model_copy(update={"ref": None})
    return config, default_branch


@router.post("/preview")
def preview_marketplace(
    request: MarketplaceSourceRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> MarketplacePreviewResponse:
    authorization = github_authorization_for(user.id, db_session)
    # End the read transaction before the GitHub calls.
    db_session.commit()
    config, default_branch = _source_config(request, authorization)
    adapter = GitHubMarketplaceAdapter(config, authorization)
    revision, repository, read = read_marketplace_archive(adapter, config.folder)
    catalog = read.entries if isinstance(read, CompleteMarketplace) else ()
    # Other repositories are not read, so the preview stays fast; the sync
    # reads them.
    built_entries = build_entries(
        catalog,
        repository,
        None,
        PREVIEW_BUDGET,
        lambda _names: {},
        started=monotonic(),
    )
    # The generator holds the marketplace files only for the local entries.
    del repository
    previews: dict[str, MarketplacePreviewEntry] = {}
    # The needs of each ready entry, turned into views after the builds, so
    # no transaction is open while they run.
    needs_by_key: dict[str, list[PluginNeed]] = {}
    for entry in built_entries:
        if isinstance(entry, LocalPlugin | RemotePlugin):
            # A remote entry, or one past the preview's budget; the preview
            # shows what the marketplace file says about it.
            description = entry.entry.get("description")
            version = entry.entry.get("version")
            previews[entry.entry_key] = MarketplacePreviewEntry(
                key=entry.entry_key,
                path=None,
                status=MarketplaceEntryStatus.CHECKED_DURING_SYNC,
                reason=None,
                description=description if isinstance(description, str) else None,
                version=version if isinstance(version, str) else None,
                source=f"{entry.source.owner}/{entry.source.repo}"
                if isinstance(entry, RemotePlugin)
                else None,
            )
        elif not isinstance(entry, ReadyPlugin):
            result = entry_result(entry)
            previews[entry.entry_key] = MarketplacePreviewEntry(
                key=result.key,
                path=result.path,
                status=result.status,
                reason=result.reason,
                reason_code=result.reason_code,
                unused_parts=result.unused_parts,
            )
        else:
            manifest = entry.bundle.manifest
            needs_by_key[entry.entry_key] = entry.bundle.needs
            previews[entry.entry_key] = MarketplacePreviewEntry(
                key=entry.entry_key,
                path=entry.path,
                status=MarketplaceEntryStatus.OK,
                reason=None,
                description=manifest.description,
                version=manifest.version,
                skills=[
                    MarketplacePreviewSkill(
                        name=skill.content.name, description=skill.content.description
                    )
                    for skill in entry.bundle.skills
                ],
                warnings=entry.bundle.warnings,
            )
    integrations = list_member_integrations(user, db_session, each_integration=True)
    for key, needs in needs_by_key.items():
        previews[key].needs = member_need_views(
            needs,
            integrations,
            can_set_up_integrations(user),
            can_add_own_integrations(user),
        )
    added_personal, added_company = source_added_for(
        config, user.id, db_session, default_branch
    )
    return MarketplacePreviewResponse(
        repository=config.repository,
        folder=config.folder,
        ref=config.ref,
        revision=revision,
        status="complete" if isinstance(read, CompleteMarketplace) else "failed",
        name=read.name if isinstance(read, CompleteMarketplace) else None,
        reason=read.reason if isinstance(read, FailedMarketplace) else None,
        entries=[previews[entry.entry_key] for entry in catalog],
        added_personal=added_personal,
        added_company=added_company,
    )


@router.post("")
def create_marketplace(
    http_request: Request,
    request: MarketplaceCreateRequest,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> MarketplaceDetail:
    manager = _is_manager(user, http_request)
    _authorize_scope(request.scope, manager)
    assert_can_create_plugins(user)
    config, default_branch = _source_config(
        request, github_authorization_for(user.id, db_session)
    )
    policy = request.default_installation_policy
    if request.scope == MarketplaceScope.PERSONAL and policy is not None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A personal marketplace has no default install setting.",
        )
    marketplace = create_github_marketplace__no_commit(
        name=(request.name or "").strip() or config.repository,
        config=config,
        owner_user_id=user.id if request.scope == MarketplaceScope.PERSONAL else None,
        login_user_id=user.id,
        default_installation_policy=policy or PluginInstallationPolicy.AVAILABLE,
        db_session=db_session,
        default_branch=default_branch,
    )
    marketplace_id = marketplace.id
    _request_sync(marketplace_id, background_tasks, db_session)
    _add_push_webhook(marketplace_id, db_session)
    return _detail(
        _authorized_marketplace(marketplace_id, user, manager, db_session),
        manager,
        db_session,
    )


@router.get("")
def list_marketplaces(
    http_request: Request,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> MarketplaceList:
    manager = _is_manager(user, http_request)
    return MarketplaceList(
        marketplaces=[
            _summary(marketplace, plugin_count, login_email, manager)
            for marketplace, plugin_count, login_email in list_github_marketplaces(
                user.id, db_session
            )
        ]
    )


@router.get("/{marketplace_id}")
def get_marketplace(
    http_request: Request,
    marketplace_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> MarketplaceDetail:
    manager = _is_manager(user, http_request)
    return _detail(
        _authorized_marketplace(
            marketplace_id, user, manager, db_session, read_only=True
        ),
        manager,
        db_session,
    )


@router.post("/{marketplace_id}/sync")
def sync_marketplace_now(
    http_request: Request,
    marketplace_id: UUID,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> MarketplaceDetail:
    manager = _is_manager(user, http_request)
    _authorized_marketplace(marketplace_id, user, manager, db_session)
    assert_can_create_plugins(user)
    _request_sync(marketplace_id, background_tasks, db_session)
    return _detail(
        _authorized_marketplace(marketplace_id, user, manager, db_session),
        manager,
        db_session,
    )


@router.put("/{marketplace_id}/default-access")
def set_marketplace_default_access(
    http_request: Request,
    marketplace_id: UUID,
    request: MarketplaceDefaultAccessRequest,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> MarketplaceDetail:
    manager = _is_manager(user, http_request)
    marketplace = _authorized_marketplace(marketplace_id, user, manager, db_session)
    if marketplace.owner_user_id is not None:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A personal marketplace has no default install setting.",
        )
    set_marketplace_default__no_commit(
        marketplace_id, request.installation_policy, db_session
    )
    db_session.commit()
    return _detail(
        _authorized_marketplace(marketplace_id, user, manager, db_session),
        manager,
        db_session,
    )


@router.post("/{marketplace_id}/replace-login")
def replace_marketplace_login(
    http_request: Request,
    marketplace_id: UUID,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> MarketplaceDetail:
    manager = _is_manager(user, http_request)
    _authorized_marketplace(marketplace_id, user, manager, db_session)
    # Replace login starts a sync, and a sync can add plugins.
    assert_can_create_plugins(user)
    replace_marketplace_login__no_commit(marketplace_id, user.id, db_session)
    _request_sync(marketplace_id, background_tasks, db_session)
    _add_push_webhook(marketplace_id, db_session)
    return _detail(
        _authorized_marketplace(marketplace_id, user, manager, db_session),
        manager,
        db_session,
    )


@router.delete("/{marketplace_id}")
def delete_marketplace(
    http_request: Request,
    marketplace_id: UUID,
    user: User = Depends(require_permission(Permission.BASIC_ACCESS)),
    db_session: Session = Depends(get_session),
) -> None:
    manager = _is_manager(user, http_request)
    marketplace = _authorized_marketplace(marketplace_id, user, manager, db_session)
    hook = push_hook_cleanup(marketplace, db_session)
    file_ids = delete_github_marketplace__no_commit(marketplace_id, db_session)
    db_session.commit()
    delete_files_best_effort(file_ids, _MARKETPLACE_CLEANUP)
    if hook is not None:
        hook.delete()


def _known_tenant(tenant_id: str) -> bool:
    if not MULTI_TENANT:
        return tenant_id == POSTGRES_DEFAULT_SCHEMA
    return (
        is_workspace_id(tenant_id)
        and is_valid_schema_name(tenant_id)
        and tenant_schema_exists(tenant_id)
    )


def _handle_github_push(
    tenant_id: str,
    marketplace_id: UUID,
    body: bytes,
    signature: str | None,
    event: str | None,
    background_tasks: BackgroundTasks,
) -> None:
    if not _known_tenant(tenant_id):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Marketplace not found.")
    # The API gate finds no workspace for this public route, so a gated or
    # read-only workspace is refused here.
    if MULTI_TENANT and any(
        fetch_ee_implementation_or_noop(
            "onyx.server.tenants.product_gating", check, False
        )(tenant_id)
        for check in ("is_tenant_gated", "is_tenant_read_only")
    ):
        raise OnyxError(
            OnyxErrorCode.SUBSCRIPTION_INACTIVE, "This workspace syncs no pushes."
        )
    token = CURRENT_TENANT_ID_CONTEXTVAR.set(tenant_id)
    try:
        with get_session_with_current_tenant() as db_session:
            marketplace = get_github_marketplace(marketplace_id, db_session)
            if marketplace is None or marketplace.webhook_secret is None:
                raise OnyxError(OnyxErrorCode.NOT_FOUND, "Marketplace not found.")
            secret = marketplace.webhook_secret.get_value(apply_mask=False)
            if not signature_valid(secret, body, signature):
                raise OnyxError(OnyxErrorCode.UNAUTHENTICATED, "Invalid signature.")
            pushed = event == "push" and push_matches_ref(body, marketplace.ref)
            now = datetime.now(timezone.utc)
            if marketplace.webhook_reached_at is None:
                marketplace.webhook_reached_at = now
            if pushed:
                # Saved first, so the push outlives a lost task or a failed sync.
                marketplace.webhook_pushed_at = now
            db_session.commit()
        if pushed:
            request_marketplace_sync(marketplace_id, background_tasks)
    finally:
        CURRENT_TENANT_ID_CONTEXTVAR.reset(token)


@router.post("/github-push/{tenant_id}/{marketplace_id}", status_code=204)
async def receive_github_push(
    tenant_id: str,
    marketplace_id: UUID,
    request: Request,
    background_tasks: BackgroundTasks,
) -> None:
    """GitHub's push webhook. Public: the signature made with the
    marketplace's secret is the only authentication."""
    body = await read_bounded_body(request, PUSH_MAX_BODY_BYTES)
    await run_in_threadpool(
        _handle_github_push,
        tenant_id,
        marketplace_id,
        body,
        request.headers.get("X-Hub-Signature-256"),
        request.headers.get("X-GitHub-Event"),
        background_tasks,
    )
