import httpx
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.auth.users import User
from onyx.db.constants import UNSET, UnsetType
from onyx.db.engine.sql_engine import get_session, get_session_with_current_tenant
from onyx.db.enums import Permission
from onyx.db.hook import (
    create_hook__no_commit,
    delete_hook__no_commit,
    get_hook_by_id,
    get_hook_execution_logs,
    get_hooks,
    update_hook__no_commit,
)
from onyx.db.models import Hook
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.hooks.api_dependencies import require_hook_enabled
from onyx.hooks.models import (
    HookCreateRequest,
    HookExecutionRecord,
    HookPointMetaResponse,
    HookResponse,
    HookUpdateRequest,
    HookValidateResponse,
    HookValidateStatus,
)
from onyx.hooks.registry import get_all_specs, get_hook_point_spec
from onyx.server.playground import PlaygroundRestrictedFeature, restrict_in_playground
from onyx.server.security.models import outbound_ssrf_params
from onyx.server.security.store import get_security_settings
from onyx.utils.logger import setup_logger
from onyx.utils.url import (
    OutboundSSRFParams,
    SSRFException,
    SSRFGuardClient,
    validate_outbound_http_url,
)

logger = setup_logger()

# ---------------------------------------------------------------------------
# SSRF protection
# ---------------------------------------------------------------------------


def _check_ssrf_safety(endpoint_url: str) -> OutboundSSRFParams:
    """Raise OnyxError if endpoint_url could be used for SSRF; return the policy
    it was checked against.

    Strictness follows the admin ``SSRF Protection`` setting, matching how MCP
    and OAuth endpoints treat it: at the VALIDATE_* levels private/internal
    targets are blocked; ``allow_private_network`` opens RFC1918 LAN hosts
    (self-hosted deployments calling a cluster-internal hook service) while
    loopback and cloud-metadata stay blocked; ``disabled`` also opens loopback.
    ``https_only`` is unconditional at every level.

    Delivery checks the address it connects to against the same policy (see
    ``post_json_to_endpoint``), so a later DNS answer cannot move it.

    Uses BAD_GATEWAY so the frontend maps the error to the Endpoint URL field.
    """
    params = outbound_ssrf_params(get_security_settings().ssrf_protection_level)
    try:
        validate_outbound_http_url(
            endpoint_url,
            https_only=True,
            allow_private_network=params.allow_private_network,
            block_loopback_and_link_local=params.block_loopback_and_link_local,
            block_link_local_only=params.block_link_local_only,
        )
    except (SSRFException, ValueError) as e:
        raise OnyxError(OnyxErrorCode.BAD_GATEWAY, str(e))
    return params


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _hook_to_response(hook: Hook, creator_email: str | None = None) -> HookResponse:
    return HookResponse(
        id=hook.id,
        name=hook.name,
        hook_point=hook.hook_point,
        endpoint_url=hook.endpoint_url,
        api_key_masked=(
            hook.api_key.get_value(apply_mask=True) if hook.api_key else None
        ),
        fail_strategy=hook.fail_strategy,
        timeout_seconds=hook.timeout_seconds,
        is_active=hook.is_active,
        is_reachable=hook.is_reachable,
        creator_email=(
            creator_email
            if creator_email is not None
            else (hook.creator.email if hook.creator else None)
        ),
        created_at=hook.created_at,
        updated_at=hook.updated_at,
    )


def _get_hook_or_404(
    db_session: Session,
    hook_id: int,
    include_creator: bool = False,
) -> Hook:
    hook = get_hook_by_id(
        db_session=db_session,
        hook_id=hook_id,
        include_creator=include_creator,
    )
    if hook is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, f"Hook {hook_id} not found.")
    return hook


def _raise_for_validation_failure(validation: HookValidateResponse) -> None:
    """Raise an appropriate OnyxError for a non-passed validation result."""
    if validation.status == HookValidateStatus.auth_failed:
        raise OnyxError(OnyxErrorCode.CREDENTIAL_INVALID, validation.error_message)
    if validation.status == HookValidateStatus.timeout:
        raise OnyxError(
            OnyxErrorCode.GATEWAY_TIMEOUT,
            f"Endpoint validation failed: {validation.error_message}",
        )
    raise OnyxError(
        OnyxErrorCode.BAD_GATEWAY,
        f"Endpoint validation failed: {validation.error_message}",
    )


def _validate_endpoint(
    endpoint_url: str,
    api_key: str | None,
    timeout_seconds: float,
) -> HookValidateResponse:
    """Check whether endpoint_url is reachable by sending an empty POST request.

    We use POST since hook endpoints expect POST requests. The server will typically
    respond with 4xx (missing/invalid body) — that is fine. Any HTTP response means
    the server is up and routable. A 401/403 response returns auth_failed
    (not reachable — indicates the api_key is invalid).

    Timeout handling:
    - Any httpx.TimeoutException (ConnectTimeout, ReadTimeout, WriteTimeout, PoolTimeout) →
      timeout (operator should consider increasing timeout_seconds).
    - All other exceptions → cannot_connect.
    """
    ssrf_policy = _check_ssrf_safety(endpoint_url)
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        with SSRFGuardClient(
            ssrf_policy, timeout=timeout_seconds, follow_redirects=False
        ) as client:
            response = client.post(endpoint_url, headers=headers)
        if response.status_code in (401, 403):
            return HookValidateResponse(
                status=HookValidateStatus.auth_failed,
                error_message=f"Authentication failed (HTTP {response.status_code})",
            )
        return HookValidateResponse(status=HookValidateStatus.passed)
    except httpx.TimeoutException as exc:
        # Any timeout (connect, read, or write) means the configured timeout_seconds
        # is too low for this endpoint. Report as timeout so the UI directs the user
        # to increase the timeout setting.
        logger.warning(
            "Hook endpoint validation: timeout for %s",
            endpoint_url,
            exc_info=exc,
        )
        return HookValidateResponse(
            status=HookValidateStatus.timeout,
            error_message="Endpoint timed out — consider increasing timeout_seconds.",
        )
    except Exception as exc:
        logger.warning(
            "Hook endpoint validation: connection error for %s",
            endpoint_url,
            exc_info=exc,
        )
        return HookValidateResponse(
            status=HookValidateStatus.cannot_connect, error_message=str(exc)
        )


# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

router = APIRouter(
    prefix="/admin/hooks",
    dependencies=[Depends(restrict_in_playground(PlaygroundRestrictedFeature.HOOKS))],
)


# ---------------------------------------------------------------------------
# Hook endpoints
# ---------------------------------------------------------------------------


@router.get("/specs")
def get_hook_point_specs(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
) -> list[HookPointMetaResponse]:
    return [
        HookPointMetaResponse(
            hook_point=spec.hook_point,
            display_name=spec.display_name,
            description=spec.description,
            docs_url=spec.docs_url,
            input_schema=spec.input_schema,
            output_schema=spec.output_schema,
            default_timeout_seconds=spec.default_timeout_seconds,
            default_fail_strategy=spec.default_fail_strategy,
            fail_hard_description=spec.fail_hard_description,
        )
        for spec in get_all_specs()
    ]


@router.get("")
def list_hooks(
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
    db_session: Session = Depends(get_session),
) -> list[HookResponse]:
    hooks = get_hooks(db_session=db_session, include_creator=True)
    return [_hook_to_response(h) for h in hooks]


@router.post("")
def create_hook(
    req: HookCreateRequest,
    user: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
    db_session: Session = Depends(get_session),
) -> HookResponse:
    """Create a new hook. The endpoint is validated before persisting — creation fails if
    the endpoint cannot be reached or the api_key is invalid. Hooks are created active.
    """
    spec = get_hook_point_spec(req.hook_point)
    api_key = req.api_key.get_secret_value() if req.api_key else None
    validation = _validate_endpoint(
        endpoint_url=req.endpoint_url,
        api_key=api_key,
        timeout_seconds=req.timeout_seconds or spec.default_timeout_seconds,
    )
    if validation.status != HookValidateStatus.passed:
        _raise_for_validation_failure(validation)

    hook = create_hook__no_commit(
        db_session=db_session,
        name=req.name,
        hook_point=req.hook_point,
        endpoint_url=req.endpoint_url,
        api_key=api_key,
        fail_strategy=req.fail_strategy or spec.default_fail_strategy,
        timeout_seconds=req.timeout_seconds or spec.default_timeout_seconds,
        is_active=True,
        is_reachable=True,
        creator_id=user.id,
    )
    db_session.commit()
    return _hook_to_response(hook, creator_email=user.email)


@router.get("/{hook_id}")
def get_hook(
    hook_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
    db_session: Session = Depends(get_session),
) -> HookResponse:
    hook = _get_hook_or_404(db_session, hook_id, include_creator=True)
    return _hook_to_response(hook)


@router.patch("/{hook_id}")
def update_hook(
    hook_id: int,
    req: HookUpdateRequest,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
    db_session: Session = Depends(get_session),
) -> HookResponse:
    """Update hook fields. If endpoint_url, api_key, or timeout_seconds changes, the
    endpoint is re-validated using the effective values. For active hooks the update is
    rejected on validation failure, keeping live traffic unaffected. For inactive hooks
    the update goes through regardless and is_reachable is updated to reflect the result.

    Note: if an active hook's endpoint is currently down, even a timeout_seconds-only
    increase will be rejected. The recovery flow is: deactivate → update → reactivate.
    """
    # api_key: UNSET = no change, None = clear, value = update
    api_key: str | None | UnsetType
    if "api_key" not in req.model_fields_set:
        api_key = UNSET
    elif req.api_key is None:
        api_key = None
    else:
        api_key = req.api_key.get_secret_value()

    endpoint_url_changing = "endpoint_url" in req.model_fields_set
    api_key_changing = not isinstance(api_key, UnsetType)
    timeout_changing = "timeout_seconds" in req.model_fields_set

    validated_is_reachable: bool | None = None
    if endpoint_url_changing or api_key_changing or timeout_changing:
        existing = _get_hook_or_404(db_session, hook_id)
        effective_url: str = (  # ty: ignore[invalid-assignment]
            req.endpoint_url
            if endpoint_url_changing
            else existing.endpoint_url  # endpoint_url is required on create and cannot be cleared on update
        )
        effective_api_key: str | None = (
            (api_key if not isinstance(api_key, UnsetType) else None)
            if api_key_changing
            else (
                existing.api_key.get_value(apply_mask=False)
                if existing.api_key
                else None
            )
        )
        effective_timeout: float = (  # ty: ignore[invalid-assignment]
            req.timeout_seconds
            if timeout_changing
            else existing.timeout_seconds  # req.timeout_seconds is non-None when timeout_changing (validated by HookUpdateRequest)
        )
        validation = _validate_endpoint(
            endpoint_url=effective_url,
            api_key=effective_api_key,
            timeout_seconds=effective_timeout,
        )
        if existing.is_active and validation.status != HookValidateStatus.passed:
            _raise_for_validation_failure(validation)
        validated_is_reachable = validation.status == HookValidateStatus.passed

    hook = update_hook__no_commit(
        db_session=db_session,
        hook_id=hook_id,
        name=req.name,
        endpoint_url=(req.endpoint_url if endpoint_url_changing else UNSET),
        api_key=api_key,
        fail_strategy=req.fail_strategy,
        timeout_seconds=req.timeout_seconds,
        is_reachable=validated_is_reachable,
        include_creator=True,
    )
    db_session.commit()
    return _hook_to_response(hook)


@router.delete("/{hook_id}")
def delete_hook(
    hook_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
    db_session: Session = Depends(get_session),
) -> None:
    delete_hook__no_commit(db_session=db_session, hook_id=hook_id)
    db_session.commit()


@router.post("/{hook_id}/activate")
def activate_hook(
    hook_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
    db_session: Session = Depends(get_session),
) -> HookResponse:
    hook = _get_hook_or_404(db_session, hook_id)
    if not hook.endpoint_url:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Hook has no endpoint URL configured."
        )

    api_key = hook.api_key.get_value(apply_mask=False) if hook.api_key else None
    validation = _validate_endpoint(
        endpoint_url=hook.endpoint_url,
        api_key=api_key,
        timeout_seconds=hook.timeout_seconds,
    )
    if validation.status != HookValidateStatus.passed:
        # Persist is_reachable=False in a separate session so the request
        # session has no commits on the failure path and the transaction
        # boundary stays clean.
        if hook.is_reachable is not False:
            with get_session_with_current_tenant() as side_session:
                update_hook__no_commit(
                    db_session=side_session, hook_id=hook_id, is_reachable=False
                )
                side_session.commit()
        _raise_for_validation_failure(validation)

    hook = update_hook__no_commit(
        db_session=db_session,
        hook_id=hook_id,
        is_active=True,
        is_reachable=True,
        include_creator=True,
    )
    db_session.commit()
    return _hook_to_response(hook)


@router.post("/{hook_id}/validate")
def validate_hook(
    hook_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
    db_session: Session = Depends(get_session),
) -> HookValidateResponse:
    hook = _get_hook_or_404(db_session, hook_id)
    if not hook.endpoint_url:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "Hook has no endpoint URL configured."
        )

    api_key = hook.api_key.get_value(apply_mask=False) if hook.api_key else None
    validation = _validate_endpoint(
        endpoint_url=hook.endpoint_url,
        api_key=api_key,
        timeout_seconds=hook.timeout_seconds,
    )
    validation_passed = validation.status == HookValidateStatus.passed
    if hook.is_reachable != validation_passed:
        update_hook__no_commit(
            db_session=db_session, hook_id=hook_id, is_reachable=validation_passed
        )
        db_session.commit()
    return validation


@router.post("/{hook_id}/deactivate")
def deactivate_hook(
    hook_id: int,
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
    db_session: Session = Depends(get_session),
) -> HookResponse:
    hook = update_hook__no_commit(
        db_session=db_session,
        hook_id=hook_id,
        is_active=False,
        include_creator=True,
    )
    db_session.commit()
    return _hook_to_response(hook)


# ---------------------------------------------------------------------------
# Execution log endpoints
# ---------------------------------------------------------------------------


@router.get("/{hook_id}/execution-logs")
def list_hook_execution_logs(
    hook_id: int,
    limit: int = Query(default=10, ge=1, le=100),
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    _hook_enabled: None = Depends(require_hook_enabled),
    db_session: Session = Depends(get_session),
) -> list[HookExecutionRecord]:
    _get_hook_or_404(db_session, hook_id)
    logs = get_hook_execution_logs(db_session=db_session, hook_id=hook_id, limit=limit)
    return [
        HookExecutionRecord(
            error_message=log.error_message,
            status_code=log.status_code,
            duration_ms=log.duration_ms,
            created_at=log.created_at,
        )
        for log in logs
    ]
