"""Gate addon: enforces approval policy on identified sandbox egress.

Managed actions require a verified session and current permission settings.
Recognition failures block forwarding; unrelated traffic remains ungated.
"""

import asyncio
import base64
import binascii
import contextlib
import json
from collections.abc import Callable
from functools import partial
from typing import Any
from uuid import UUID

from mitmproxy import connection, http
from mitmproxy.net.http import url
from mitmproxy.proxy import server_hooks
from sqlalchemy.orm import Session

from onyx.cache.interface import CACHE_TRANSIENT_ERRORS, CacheBackend
from onyx.chat.auto_approval import AUTO_APPROVAL_TIMEOUT_S, decide_auto_approval
from onyx.chat.models import (
    AutoApprovalCall,
    AutoApprovalDecision,
    AutoApprovalVerdict,
)
from onyx.configs.sandbox_configs import (
    SANDBOX_APPROVAL_WAIT_TIMEOUT_SECONDS,
)
from onyx.db import action_approval
from onyx.db.chat import get_chat_session_for_user
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import (
    ActionPolicy,
    ApprovalDecidedVia,
    ApprovalDecision,
    IncognitoRecordMode,
    IntegrationKind,
    record_mode_persists_content,
)
from onyx.db.integration import get_integration_by_id
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import OTHER_REQUEST_ACTION_KEY, EffectivePolicy
from onyx.integrations.policy import (
    KnownAgent,
    always_asks,
    chat_session_integrations,
    resolve_chat_action_policies,
)
from onyx.llm.factory import get_auto_approval_client
from onyx.sandbox_proxy import approval_cache
from onyx.sandbox_proxy.credential_injection import CredentialInjectionDispatcher
from onyx.sandbox_proxy.destination_policy import (
    clear_destination,
    is_node_only_api_path,
    is_onyx_host,
    pin_destination,
    resolve_destination,
)
from onyx.sandbox_proxy.errors import SandboxProxyError, http_403
from onyx.sandbox_proxy.logging_utils import (
    APPROVAL_DECIDED_FIELDS,
    EGRESS_APPROVAL_MATCHED_FIELDS,
    EGRESS_SESSION_MATCHED_FIELDS,
    EGRESS_TARGET_FIELDS,
    approval_decided_args,
    credential_outcome_label,
    egress_approval_matched_args,
    egress_session_matched_args,
    egress_target_args,
    full_log_id,
    sandbox_log_label,
    short_log_id,
)
from onyx.sandbox_proxy.matching import (
    AllMatchedActions,
    GatedTarget,
    MatchedAction,
    actions_requiring_approval,
)
from onyx.sandbox_proxy.mcp_jsonrpc import MCP_UNCLASSIFIABLE_ACTION_TYPE
from onyx.sandbox_proxy.models import (
    DestinationPolicyConfig,
    InjectionContext,
    InjectionOutcome,
    McpProtocolRequest,
)
from onyx.sandbox_proxy.request_evaluator import RequestEvaluator
from onyx.sandbox_proxy.resolvers.integration import IntegrationResolver
from onyx.sandbox_proxy.sandbox_identity.models import ResolvedSandbox, SessionContext
from onyx.sandbox_proxy.sandbox_identity.resolution import (
    SandboxIdentityResolver,
    source_ip,
)
from onyx.sandbox_proxy.sandbox_identity.signed import (
    SESSION_HINT_HEADER,
    SignedIdentityError,
    SignedIdentityVerifier,
    parse_signed_identity_header,
)
from onyx.skills.hook_runtime import preset_action_keys
from onyx.tools.tool_name import model_tool_name
from onyx.tracing.framework.create import ChatTraceMetadata, ensure_trace
from onyx.tracing.framework.traces import TraceContentMode
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import (
    CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR,
    CURRENT_TENANT_ID_CONTEXTVAR,
    CURRENT_USER_ID_CONTEXTVAR,
)

logger = setup_logger()

# Bodies over this cap are fail-closed (rejected), not parsed by the matcher.
# 32 MiB = Anthropic's Messages API request-body limit, so the proxy is never
# the false blocker: anything the upstream would accept passes through, and a
# genuinely oversized request gets the upstream's own 413, not an opaque 403.
PARSER_MAX_BODY_BYTES = 32 * 1024 * 1024


CacheFactory = Callable[[str], CacheBackend]


_GATE_POLICY: dict[EffectivePolicy, ActionPolicy] = {
    EffectivePolicy.ALLOW: ActionPolicy.ALWAYS,
    # The Auto Approve Model decides the request first (MatchedAction.auto).
    EffectivePolicy.AUTO: ActionPolicy.ASK,
    EffectivePolicy.ASK: ActionPolicy.ASK,
    EffectivePolicy.BLOCKED: ActionPolicy.DENY,
}


def resolve_gate_policies(
    db_session: Session,
    *,
    recognized_actions: AllMatchedActions,
    user_id: UUID,
    chat_session_id: UUID,
    agent_id: int,
) -> dict[str, EffectivePolicy]:
    """The stored policy of each recognized action: the policies of agent
    `agent_id` in the chat, with no chat grant and no run mode, so an Ask stays
    Ask and an Auto stays Auto. An action that the agent or a preset hook of
    the user's plugins sets arguments for is blocked: the proxy cannot
    replace the arguments of a request."""
    integration = get_integration_by_id(
        recognized_actions.target.integration_id, db_session
    )
    if integration is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Integration no longer exists")
    action_ids = {
        action.action_type: action.action_id for action in recognized_actions.actions
    }
    resolved = resolve_chat_action_policies(
        db_session,
        integration=integration,
        action_ids=set(action_ids.values()),
        user_id=user_id,
        chat_session_id=chat_session_id,
        agent=KnownAgent(agent_id),
    )
    held = (
        chat_session_integrations(
            db_session, user_id, chat_session_id, KnownAgent(agent_id)
        )
        or {}
    ).get(integration.id)
    overridden_ids = held.settings.argument_overrides if held is not None else {}
    overridden = {
        key for key, action_id in action_ids.items() if action_id in overridden_ids
    }
    user = fetch_user_by_id(db_session, user_id)
    if user is not None:
        overridden |= preset_action_keys(
            user,
            integration.id,
            recognized_actions.target.mcp_server_id,
            action_ids,
            db_session,
        )
    policies: dict[str, EffectivePolicy] = {}
    for key, action_id in action_ids.items():
        policy = EffectivePolicy.BLOCKED if key in overridden else resolved[action_id]
        # The request names the action by its key; an action that always
        # asks asks also before its stored row exists.
        if (
            action_id is None
            and always_asks(integration.kind, key)
            and policy is not EffectivePolicy.BLOCKED
        ):
            policy = EffectivePolicy.ASK
        policies[key] = policy
    return policies


class ParkedApprovals:
    """Approvals the proxy is currently parked on, grouped by tenant.

    Mutated only from the event loop; the drain reads via `snapshot()` to
    iterate safely while the source mutates.
    """

    def __init__(self) -> None:
        self._by_tenant: dict[str, set[UUID]] = {}

    def add(self, tenant_id: str, approval_id: UUID) -> None:
        self._by_tenant.setdefault(tenant_id, set()).add(approval_id)

    def remove(self, tenant_id: str, approval_id: UUID) -> None:
        parked = self._by_tenant.get(tenant_id)
        if parked is None:
            return
        parked.discard(approval_id)
        if not parked:
            del self._by_tenant[tenant_id]

    def snapshot(self) -> list[tuple[str, set[UUID]]]:
        """One-shot copy safe to iterate while the source mutates."""
        return [(tenant_id, ids.copy()) for tenant_id, ids in self._by_tenant.items()]


class GateAddon:
    """mitmproxy addon that gates external-app requests on user approval."""

    def __init__(
        self,
        identity: SandboxIdentityResolver,
        request_evaluator: RequestEvaluator,
        cache_factory: CacheFactory,
        proxy_instance_id: str,
        credential_dispatcher: CredentialInjectionDispatcher,
        destination_policy: DestinationPolicyConfig,
        stream_responses: bool = True,
        integration_resolver: IntegrationResolver | None = None,
        signed_identity: SignedIdentityVerifier | None = None,
    ) -> None:
        self._signed_identity = signed_identity
        # client connection id -> identity verified from the relay's signed
        # header on the connection's first request (CONNECT or plain HTTP).
        self._conn_signed_sandboxes: dict[str, ResolvedSandbox] = {}
        # Signed connection id -> id of the plain-HTTP flow that bound it. The
        # relay forces `Connection: close`, so any other plain flow is rejected.
        self._conn_signed_plain_flow: dict[str, str] = {}
        # Connections whose first request carried no signed header; they keep
        # the IP identity and can never switch to a signed one.
        self._conn_unsigned: set[str] = set()
        self._destination_policy = destination_policy
        self._integration_resolver = integration_resolver
        self._identity = identity
        self._request_evaluator = request_evaluator
        self._cache_factory = cache_factory
        self._proxy_instance_id = proxy_instance_id
        self._credential_dispatcher = credential_dispatcher
        self._stream_responses = stream_responses
        # Invariant: `_save_parked_approval` is the only writer; the `finally`
        # after it in `request` is the only remover.
        self._parked = ParkedApprovals()
        # Set when the SIGTERM drain starts; a save that ends later is not parked.
        self._draining = False
        # client connection id -> session tag, captured from the CONNECT's
        # Proxy-Authorization (only place it's visible for MITM'd HTTPS).
        self._conn_session_tags: dict[str, str] = {}
        # Eager CONNECT opens TCP before mitmproxy marks the server as TLS.
        self._conn_connect_origins: dict[str, tuple[str, int]] = {}
        # Pool selection follows request(); include pending and open upstream addresses.
        self._upstream_addresses: dict[
            str, dict[connection.Server, tuple[str, ...]]
        ] = {}
        # Tracks running `request()` coroutines so the drain can `asyncio.wait`
        # on real completion instead of sleeping. Self-cleaning.
        self._inflight_tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------
    # mitmproxy hooks
    # ------------------------------------------------------------------

    async def http_connect(self, flow: http.HTTPFlow) -> None:
        """Identify the peer and capture the CONNECT's per-session tag.

        For MITM'd HTTPS the header rides on the CONNECT, not the decrypted
        inner request, so this is the only place it's visible. Keyed by client
        connection id (one tunnel per subprocess = one session); evicted in
        `client_disconnected`. Best-effort.
        """
        # Refuse to open a tunnel to an internal address, with a clear 403 the
        # agent can act on. Best-effort early deny on the CONNECT host; the decrypted
        # inner request is re-checked in `request`, and `server_connect` is the
        # authoritative rebinding-proof enforcement (resolve-once + IP pin). The check
        # can do a blocking DNS lookup, so run it off the event loop.
        if not await self._bind_signed_identity(flow):
            return
        if (
            await asyncio.to_thread(
                resolve_destination,
                self._destination_policy,
                flow.request.host,
                flow.request.port,
                scheme="https",
                peer=flow.client_conn.peername,
                identity=self._identity,
                integration_resolver=self._integration_resolver,
                sandbox=self._conn_signed_sandboxes.get(flow.client_conn.id),
            )
            is None
        ):
            logger.info(
                "egress_denied_internal_destination phase=connect host=%s port=%s",
                flow.request.host,
                flow.request.port,
            )
            flow.response = http_403(SandboxProxyError.DESTINATION_BLOCKED)
            return

        if await asyncio.to_thread(self._resolve_sandbox, flow) is None:
            return

        conn_id = getattr(flow.client_conn, "id", None)  # ods: ignore[getattr]
        auth_header = flow.request.headers.get("Proxy-Authorization")
        tag = self._session_hint(flow) or _parse_proxy_auth_username(auth_header)

        logger.debug(
            "session_tag_capture conn=%s host=%s port=%s session=%s "
            "proxy_auth_present=%s",
            conn_id or "-",
            flow.request.host,
            flow.request.port,
            short_log_id(tag.partition(".")[0] if tag else None),
            str(auth_header is not None).lower(),
        )
        if conn_id is None:
            return
        self._conn_connect_origins[conn_id] = (flow.request.host, flow.request.port)
        if tag:
            self._conn_session_tags[conn_id] = tag

    def client_disconnected(self, client: object) -> None:
        """Drops the connection's cached session tag to bound memory."""
        conn_id = getattr(client, "id", None)  # ods: ignore[getattr]
        if conn_id is not None:
            self._conn_session_tags.pop(conn_id, None)
            self._conn_connect_origins.pop(conn_id, None)
            self._upstream_addresses.pop(conn_id, None)
            self._conn_signed_sandboxes.pop(conn_id, None)
            self._conn_signed_plain_flow.pop(conn_id, None)
            self._conn_unsigned.discard(conn_id)

    async def server_connect(self, data: server_hooks.ServerConnectionHookData) -> None:
        """Validate the final addresses and pin them while preserving TLS SNI."""
        server = data.server
        if server.error or not server.address:
            return
        host, port = server.address[0], server.address[1]
        if is_onyx_host(self._destination_policy, server.sni) or is_onyx_host(
            self._destination_policy, data.client.sni
        ):
            server.error = "destination_blocked: forbidden TLS server name"
            return
        scheme = (
            "https"
            if server.tls
            or self._conn_connect_origins.get(data.client.id) == (host, port)
            else "http"
        )
        addresses = await asyncio.to_thread(
            resolve_destination,
            self._destination_policy,
            host,
            port,
            scheme=scheme,
            peer=data.client.peername,
            identity=self._identity,
            integration_resolver=self._integration_resolver,
            sandbox=self._conn_signed_sandboxes.get(data.client.id),
        )
        if addresses is None:
            logger.info(
                "egress_denied_internal_destination phase=server_connect host=%s port=%s",
                host,
                port,
            )
            server.error = "destination_blocked: unresolved or forbidden destination"
            return
        # TLS verifies the original hostname, even before the client sends SNI.
        if server.sni is None:
            server.sni = host
        try:
            pin_destination(host, port, addresses)
        except RuntimeError:
            server.error = "destination_blocked: upstream resolver unavailable"
            return
        self._upstream_addresses.setdefault(data.client.id, {})[server] = addresses

    def server_connected(self, data: server_hooks.ServerConnectionHookData) -> None:
        clear_destination()
        upstreams = self._upstream_addresses.get(data.client.id)
        if upstreams is not None and data.server in upstreams and data.server.peername:
            upstreams[data.server] = (data.server.peername[0],)

    def server_connect_error(self, data: server_hooks.ServerConnectionHookData) -> None:
        clear_destination()
        self.server_disconnected(data)

    def server_disconnected(self, data: server_hooks.ServerConnectionHookData) -> None:
        upstreams = self._upstream_addresses.get(data.client.id)
        if upstreams is not None:
            upstreams.pop(data.server, None)
            if not upstreams:
                self._upstream_addresses.pop(data.client.id, None)

    def responseheaders(self, flow: http.HTTPFlow) -> None:
        """
        Streams the response body to the sandbox instead of buffering it whole.

        Must run here, not in `response`: by then the body is already buffered.
        """
        if not self._stream_responses:
            return
        if flow.response is not None:
            flow.response.stream = True

    async def request(self, flow: http.HTTPFlow) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._inflight_tasks.add(task)
            task.add_done_callback(self._inflight_tasks.discard)

        if not await self._bind_signed_identity(flow):
            return
        if is_node_only_api_path(
            self._destination_policy,
            flow.request.host,
            flow.request.port,
            flow.request.path_components,
        ):
            logger.warning(
                "egress_denied_node_route method=%s host=%s port=%s",
                flow.request.method,
                flow.request.host,
                flow.request.port,
            )
            flow.response = http_403(SandboxProxyError.DESTINATION_BLOCKED)
            return
        upstream_addresses = tuple(
            address
            for server, addresses in self._upstream_addresses.get(
                flow.client_conn.id, {}
            ).items()
            if server.address == (flow.request.host, flow.request.port)
            and server.tls == (flow.request.scheme == "https")
            for address in addresses
        )
        # Deny forwards to internal addresses with a clear 403 — both plain-HTTP
        # (GET http://internal/...) and the decrypted inner request of a MITM'd
        # HTTPS tunnel, so the structured error reaches the agent regardless of
        # scheme. `server_connect` is the authoritative rebinding-proof backstop +
        # pin. Resolution can block, so run it off the event loop.
        if (
            await asyncio.to_thread(
                resolve_destination,
                self._destination_policy,
                flow.request.host,
                flow.request.port,
                scheme=flow.request.scheme,
                peer=flow.client_conn.peername,
                identity=self._identity,
                integration_resolver=self._integration_resolver,
                upstream_addresses=upstream_addresses,
                sandbox=self._conn_signed_sandboxes.get(flow.client_conn.id),
                host_header=flow.request.host_header,
            )
            is None
        ):
            logger.info(
                "egress_denied_internal_destination phase=request host=%s port=%s",
                flow.request.host,
                flow.request.port,
            )
            flow.response = http_403(SandboxProxyError.DESTINATION_BLOCKED)
            return

        gate_target = await self._resolve_and_match(flow)
        # Strip the in-band session tags so they never reach the origin
        flow.request.headers.pop("Proxy-Authorization", None)
        if self._signed_identity is not None:
            flow.request.headers.pop(SESSION_HINT_HEADER, None)
        if gate_target is None:
            return
        ctx, matched_actions = gate_target

        # One guarded forwarding path: addon errors must not authorize egress.
        approval_id: UUID | None = None
        try:
            if matched_actions.governing_action.policy is ActionPolicy.ASK:
                payload = _approval_payload(flow, matched_actions)
                approval_id = await self._approve_without_card(
                    ctx, matched_actions, payload
                )
                if approval_id is None:
                    approval_id = await self._save_parked_approval(
                        ctx, matched_actions, payload
                    )
                    try:
                        # Close the race with a session grant created during persistence.
                        if (
                            await asyncio.to_thread(
                                self._apply_session_grant,
                                ctx,
                                matched_actions,
                                payload,
                                approval_id=approval_id,
                            )
                            is not None
                        ):
                            decision = ApprovalDecision.APPROVED
                        elif not (
                            await asyncio.to_thread(self._command_in_foreground, ctx)
                        ):
                            # The command's call ended during persistence, so no
                            # card can show this request.
                            decision = await asyncio.to_thread(
                                self._claim_expired_or_read_winner,
                                approval_id,
                                ctx.tenant_id,
                            )
                            if decision is ApprovalDecision.EXPIRED:
                                flow.response = _approval_needs_tool(matched_actions)
                                return
                        else:
                            decision = await self._await_decision(
                                approval_id, ctx, matched_actions
                            )
                    except asyncio.CancelledError:
                        # The sandbox closed the socket: end the row, then
                        # re-raise so mitmproxy releases the flow.
                        await self._end_cancelled_row(approval_id, ctx.tenant_id)
                        raise
                    finally:
                        self._parked.remove(ctx.tenant_id, approval_id)
                    if decision is ApprovalDecision.REJECTED and (
                        await asyncio.to_thread(
                            self._rejected_by_policy, approval_id, ctx.tenant_id
                        )
                    ):
                        flow.response = http_403(SandboxProxyError.POLICY_DENIED)
                        return
                    self._write_response_for_decision(flow, decision)
                    if decision is not ApprovalDecision.APPROVED:
                        return
                current = await asyncio.to_thread(
                    self._recheck_approval, flow, ctx, matched_actions, approval_id
                )
                if current is None:
                    return
                matched_actions = current
            current_policy = matched_actions.governing_action.policy
            # Off-thread: resolvers may refresh an expiring OAuth token before
            # rendering headers; keep that off the proxy event loop so a slow token
            # endpoint stalls only this request, not every in-flight flow.
            injection = await asyncio.to_thread(
                self._dispatch_injection_or_block,
                flow,
                sandbox=ctx.without_session(),
                matched_actions=matched_actions,
            )
            if approval_id is None:
                fields = EGRESS_SESSION_MATCHED_FIELDS
                args = egress_session_matched_args(
                    flow, ctx, matched_actions, current_policy
                )
            else:
                fields = EGRESS_APPROVAL_MATCHED_FIELDS
                args = egress_approval_matched_args(
                    flow, ctx, matched_actions, current_policy, approval_id
                )

            if injection is InjectionOutcome.BLOCKED:
                logger.warning(
                    "egress_block " + fields + " reason=%s credential_outcome=%s",
                    *args,
                    SandboxProxyError.CREDENTIAL_ERROR.value,
                    credential_outcome_label(injection),
                )
            else:
                logger.info(
                    "egress_allow " + fields + " credential_outcome=%s",
                    *args,
                    credential_outcome_label(injection),
                )
        except Exception:
            logger.exception(
                "approval_unhandled_error tenant=%s sandbox=%s session=%s "
                "approval=%s app_name=%r action_type=%s session_id=%s approval_id=%s",
                ctx.tenant_id,
                sandbox_log_label(ctx),
                short_log_id(ctx.session_id),
                short_log_id(approval_id),
                matched_actions.app_name,
                matched_actions.governing_action.action_type,
                full_log_id(ctx.session_id),
                full_log_id(approval_id),
            )
            flow.response = http_403(SandboxProxyError.INTERNAL_ERROR)
            if approval_id is not None:
                await asyncio.to_thread(
                    self._terminalize_after_unhandled_error, approval_id, ctx.tenant_id
                )

    def _recheck_approval(
        self,
        flow: http.HTTPFlow,
        ctx: SessionContext,
        matched_actions: AllMatchedActions,
        approval_id: UUID,
    ) -> AllMatchedActions | None:
        """Recheck the original execution and persisted decision before forwarding."""
        # The owner may lose the chat (deactivation, no Chat access) while
        # the request waits.
        if (
            self._identity.resolve_chat_session(
                ctx.session_id, ctx.user_id, ctx.tenant_id
            )
            is None
        ):
            flow.response = http_403(SandboxProxyError.NOT_AUTHORIZED)
            return None
        recognized = self._request_evaluator.evaluate(
            flow.request,
            ctx.tenant_id,
            ctx.user_id,
            lambda: (ctx.session_id, ctx.chat_agent_id),
        )
        if (
            not isinstance(recognized, AllMatchedActions)
            or recognized.target.integration_id != matched_actions.target.integration_id
            or {a.action_type for a in recognized.actions}
            != {a.action_type for a in matched_actions.actions}
        ):
            flow.response = http_403(SandboxProxyError.POLICY_DENIED)
            return None
        current_actions = self._resolve_request_policies(ctx, recognized)
        if current_actions.governing_action.policy is ActionPolicy.DENY:
            flow.response = http_403(SandboxProxyError.POLICY_DENIED)
            return None
        with get_session_with_tenant(tenant_id=ctx.tenant_id) as db:
            approval = action_approval.get_action_approval(db, approval_id)
            owned = (
                approval is not None
                and approval.chat_session_id == ctx.session_id
                and approval.command_id == ctx.chat_command_id
            )
            if (
                approval is None
                or not owned
                or approval.decision is not ApprovalDecision.APPROVED
            ):
                flow.response = http_403(SandboxProxyError.NOT_AUTHORIZED)
                return None
            # A command approval covers the Ask actions of its own row, so the
            # request needs no saved grant (the grant serves later requests).
            if (
                current_actions.governing_action.policy is ActionPolicy.ASK
                and approval.decided_via is ApprovalDecidedVia.COMMAND_GRANT
                and not set(
                    actions_requiring_approval(current_actions.actions)
                ).issubset(actions_requiring_approval(approval.actions))
            ):
                flow.response = http_403(SandboxProxyError.NOT_AUTHORIZED)
                return None
            # The model's approval covers only actions that are still Auto.
            if (
                current_actions.governing_action.policy is ActionPolicy.ASK
                and approval.decided_via is ApprovalDecidedVia.AUTO_MODEL
                and not _auto_only(current_actions)
            ):
                flow.response = http_403(SandboxProxyError.NOT_AUTHORIZED)
                return None
        return current_actions

    # --------------------------------------------------------------------------
    # request() helpers
    # --------------------------------------------------------------------------

    async def _resolve_and_match(
        self, flow: http.HTTPFlow
    ) -> tuple[SessionContext, AllMatchedActions] | None:
        """Recognize actions, resolve execution identity, then apply live settings."""
        sandbox: ResolvedSandbox | None = self._resolve_sandbox(flow)
        if sandbox is None:
            return None

        # raw_content is None for streamed bodies; treat None as oversize so a
        # future stream opt-in can't silently bypass the cap.
        raw = flow.request.raw_content
        if raw is None or len(raw) > PARSER_MAX_BODY_BYTES:
            logger.info(
                "egress_block "
                + EGRESS_TARGET_FIELDS
                + " reason=%s body_bytes=%s body_limit=%s",
                *egress_target_args(flow, sandbox),
                SandboxProxyError.BODY_TOO_LARGE.value,
                "-" if raw is None else len(raw),
                PARSER_MAX_BODY_BYTES,
            )
            flow.response = http_403(SandboxProxyError.BODY_TOO_LARGE)
            return None

        tag = self._extract_session_tag(flow)
        try:
            matched_actions = await asyncio.to_thread(
                self._evaluate, flow, sandbox, tag
            )
        except Exception:
            logger.exception("request_recognition_failed tenant=%s", sandbox.tenant_id)
            flow.response = http_403(SandboxProxyError.INTERNAL_ERROR)
            return None

        if matched_actions is None:
            # Off-thread like the ALWAYS path: host-claiming resolvers may hit
            # the DB or refresh an expiring OAuth token before injecting.
            injection = await asyncio.to_thread(
                self._dispatch_injection_or_block,
                flow,
                sandbox=sandbox,
                matched_actions=None,
            )
            if injection is InjectionOutcome.BLOCKED:
                logger.warning(
                    "egress_block "
                    + EGRESS_TARGET_FIELDS
                    + " reason=%s credential_outcome=%s",
                    *egress_target_args(flow, sandbox),
                    SandboxProxyError.CREDENTIAL_ERROR.value,
                    credential_outcome_label(injection),
                )
            elif injection is not InjectionOutcome.PASS_THROUGH:
                logger.info(
                    "egress_allow "
                    + EGRESS_TARGET_FIELDS
                    + " policy=%s credential_outcome=%s",
                    *egress_target_args(flow, sandbox),
                    "off_catalog",
                    credential_outcome_label(injection),
                )
            return None

        if "upgrade" in flow.request.headers:
            # Frames after an upgrade would carry the credential unchecked.
            logger.info("egress_block_upgrade host=%s", flow.request.host)
            flow.response = http_403(SandboxProxyError.POLICY_DENIED)
            return None
        action_label = (
            matched_actions.governing_action.action_type
            if isinstance(matched_actions, AllMatchedActions)
            else "MCP protocol"
        )
        try:
            session = await asyncio.to_thread(
                self._resolve_gated_session, flow, sandbox, tag
            )
        except Exception:
            logger.exception(
                "session_lookup_error tenant=%s sandbox=%s host=%s app_name=%r "
                "action_type=%s",
                sandbox.tenant_id,
                sandbox_log_label(sandbox),
                flow.request.host,
                matched_actions.target.app_name,
                action_label,
            )
            flow.response = http_403(SandboxProxyError.NO_ACTIVE_SESSION)
            return None
        if session is None:
            logger.info(
                "egress_block " + EGRESS_TARGET_FIELDS + " reason=%s",
                *egress_target_args(flow, sandbox),
                SandboxProxyError.NO_ACTIVE_SESSION.value,
            )
            flow.response = http_403(SandboxProxyError.NO_ACTIVE_SESSION)
            return None

        if isinstance(matched_actions, McpProtocolRequest):
            try:
                await asyncio.to_thread(
                    self._dispatch_injection_or_block,
                    flow,
                    sandbox=sandbox,
                    matched_actions=None,
                    protocol_target=matched_actions.target,
                )
            except Exception:
                logger.exception(
                    "mcp_protocol_authorization_failed tenant=%s", sandbox.tenant_id
                )
                flow.response = http_403(SandboxProxyError.INTERNAL_ERROR)
            return None

        session_id, command_id, agent_id = session
        ctx = sandbox.with_session(
            session_id, chat_command_id=command_id, chat_agent_id=agent_id
        )
        try:
            matched_actions = await asyncio.to_thread(
                self._resolve_request_policies, ctx, matched_actions
            )
        except Exception:
            logger.exception("request_policy_failed tenant=%s", sandbox.tenant_id)
            flow.response = http_403(SandboxProxyError.INTERNAL_ERROR)
            return None
        if matched_actions.governing_action.policy is ActionPolicy.DENY:
            flow.response = http_403(SandboxProxyError.POLICY_DENIED)
            return None
        if (
            matched_actions.governing_action.policy is ActionPolicy.ASK
            # The Auto Approve Model can approve it with no card (`request`).
            and not _auto_only(matched_actions)
            and not await asyncio.to_thread(self._command_in_foreground, ctx)
            and not await asyncio.to_thread(self._command_grant, ctx, matched_actions)
        ):
            # Only a call that waits on the command can show a card; a
            # background process has none. A command grant needs no card.
            # The grant is read after the mark, so a grant saved before the
            # call stopped waiting is seen.
            logger.info(
                "egress_block " + EGRESS_TARGET_FIELDS + " reason=%s",
                *egress_target_args(flow, sandbox),
                SandboxProxyError.APPROVAL_NEEDS_TOOL.value,
            )
            flow.response = _approval_needs_tool(matched_actions)
            return None
        logger.debug(
            "approval_match tenant=%s sandbox=%s session=%s host=%s "
            "method=%s app_name=%r action_type=%s",
            ctx.tenant_id,
            sandbox_log_label(ctx),
            short_log_id(ctx.session_id),
            flow.request.host,
            flow.request.method,
            matched_actions.app_name,
            matched_actions.governing_action.action_type,
        )
        return ctx, matched_actions

    def _evaluate(
        self, flow: http.HTTPFlow, sandbox: ResolvedSandbox, tag: str | None
    ) -> AllMatchedActions | McpProtocolRequest | None:
        try:
            session, command, secret = (
                parse_session_tag(tag) if tag else (None, None, "")
            )
        except ValueError:
            session, command, secret = None, None, ""

        # The agent of a registered command picks the integrations. A tag that
        # does not verify matches each integration that the user can use, and
        # `_resolve_gated_session` then refuses the request.
        def chat_command() -> tuple[UUID, int] | None:
            if session is None or command is None:
                return None
            cache = self._cache_factory(sandbox.tenant_id)
            if not approval_cache.command_is_registered(
                command, session, secret, cache
            ):
                return None
            agent_id = approval_cache.command_agent(command, cache)
            return None if agent_id is None else (session, agent_id)

        return self._request_evaluator.evaluate(
            flow.request,
            sandbox.tenant_id,
            sandbox.user_id,
            chat_command if tag is not None else None,
        )

    def _resolve_request_policies(
        self,
        ctx: SessionContext,
        recognized_actions: AllMatchedActions,
    ) -> AllMatchedActions:
        """Apply the current integration policies of the user. A request
        from a chat takes the policies of the agent of that chat."""
        target = recognized_actions.target
        with get_session_with_tenant(tenant_id=ctx.tenant_id) as db:
            effective_policies = resolve_gate_policies(
                db,
                recognized_actions=recognized_actions,
                user_id=ctx.user_id,
                chat_session_id=ctx.session_id,
                agent_id=ctx.chat_agent_id,
            )
        if MCP_UNCLASSIFIABLE_ACTION_TYPE in effective_policies:
            effective_policies[MCP_UNCLASSIFIABLE_ACTION_TYPE] = EffectivePolicy.BLOCKED
        return AllMatchedActions(
            actions=tuple(
                action.model_copy(
                    update={
                        "policy": _GATE_POLICY[effective_policies[action.action_type]],
                        "auto": effective_policies[action.action_type]
                        is EffectivePolicy.AUTO,
                    }
                )
                for action in recognized_actions.actions
            ),
            target=target,
            payload=recognized_actions.payload,
        )

    def _command_in_foreground(self, ctx: SessionContext) -> bool:
        """A call of the chat's run waits on the command that sent the
        request, so a card can show it. False on a cache error."""
        try:
            return approval_cache.command_in_foreground(
                ctx.chat_command_id, ctx.session_id, self._cache_factory(ctx.tenant_id)
            )
        except CACHE_TRANSIENT_ERRORS as e:
            logger.warning(
                "approval_foreground_cache_error tenant=%s session=%s error=%r",
                ctx.tenant_id,
                short_log_id(ctx.session_id),
                str(e),
            )
            return False

    def _command_grant(
        self, ctx: SessionContext, matched_actions: AllMatchedActions
    ) -> bool:
        """The user approved these actions for the rest of the command."""
        command_id = ctx.chat_command_id
        action_types = approval_cache.command_grant_actions(matched_actions.actions)
        if not action_types:
            return False
        try:
            return approval_cache.command_grants_cover(
                command_id,
                ctx.session_id,
                matched_actions.target.integration_id,
                action_types,
                self._cache_factory(ctx.tenant_id),
            )
        except CACHE_TRANSIENT_ERRORS as e:
            logger.warning(
                "approval_grant_cache_error tenant=%s session=%s "
                "integration=%s operation=%s error=%r",
                ctx.tenant_id,
                short_log_id(ctx.session_id),
                matched_actions.target.integration_id,
                "command_check",
                str(e),
            )
            return False

    def _apply_session_grant(
        self,
        ctx: SessionContext,
        matched_actions: AllMatchedActions,
        payload: dict[str, Any],
        *,
        approval_id: UUID | None = None,
    ) -> UUID | None:
        """Apply an existing command grant in the caller's worker thread.
        ``payload`` is what the row stores, as for a row that shows a card."""
        grant = ApprovalDecidedVia.COMMAND_GRANT
        try:
            if not self._command_grant(ctx, matched_actions):
                return None
            with get_session_with_tenant(tenant_id=ctx.tenant_id) as db:
                if approval_id is None:
                    row = action_approval.insert_action_approval(
                        db,
                        chat_session_id=ctx.session_id,
                        command_id=ctx.chat_command_id,
                        actions=[
                            a.model_dump(mode="json") for a in matched_actions.actions
                        ],
                        app_name=matched_actions.app_name,
                        payload=payload,
                        integration_id=matched_actions.target.integration_id,
                        decision=ApprovalDecision.APPROVED,
                        decided_via=grant,
                    )
                    applied_approval_id = row.approval_id
                else:
                    decided = action_approval.try_record_decision(
                        db,
                        approval_id=approval_id,
                        decision=ApprovalDecision.APPROVED,
                        decided_via=grant,
                    )
                    if decided is None:
                        return None
                    applied_approval_id = approval_id
                db.commit()

            logger.info(
                "approval_decided " + APPROVAL_DECIDED_FIELDS,
                *approval_decided_args(
                    ctx,
                    applied_approval_id,
                    matched_actions,
                    decision=ApprovalDecision.APPROVED.value,
                    wake="-",
                    source=grant.value,
                ),
            )
            return applied_approval_id
        except Exception:
            logger.exception(
                "approval_grant_check_error tenant=%s sandbox=%s "
                "session=%s approval=%s app_name=%r action_type=%s session_id=%s "
                "approval_id=%s",
                ctx.tenant_id,
                sandbox_log_label(ctx),
                short_log_id(ctx.session_id),
                short_log_id(approval_id),
                matched_actions.app_name,
                matched_actions.governing_action.action_type,
                full_log_id(ctx.session_id),
                full_log_id(approval_id),
            )
            return None

    async def _approve_without_card(
        self,
        ctx: SessionContext,
        matched_actions: AllMatchedActions,
        payload: dict[str, Any],
    ) -> UUID | None:
        """The approved row of a command grant, or of the Auto Approve Model
        for a request whose asking actions are all Auto. None when the
        request needs a card; with no call that waits on the command, the
        card's row then expires at once and the request is refused."""
        approval_id = await asyncio.to_thread(
            self._apply_session_grant, ctx, matched_actions, payload
        )
        if approval_id is not None or not _auto_only(matched_actions):
            return approval_id
        return await asyncio.to_thread(
            self._auto_approve, ctx, matched_actions, payload
        )

    def _decide(
        self,
        ctx: SessionContext,
        matched_actions: AllMatchedActions,
        payload: dict[str, Any],
        asked: list[MatchedAction],
        record_mode: IncognitoRecordMode | None,
    ) -> AutoApprovalDecision:
        """The Auto Approve Model's answer, in a root trace for the chat. No
        database session is open while the model decides."""
        with ensure_trace(
            "sandbox_proxy_auto_approval",
            group_id=str(ctx.session_id),
            metadata=ChatTraceMetadata(
                chat_session_id=str(ctx.session_id),
                user_id=str(ctx.user_id),
            ).model_dump(),
            content_mode=(
                TraceContentMode.FULL
                if record_mode_persists_content(record_mode)
                else TraceContentMode.METADATA_ONLY
            ),
        ):
            return decide_auto_approval(
                partial(get_auto_approval_client, timeout=AUTO_APPROVAL_TIMEOUT_S),
                AutoApprovalCall(
                    tool_name=", ".join(a.action_type for a in asked),
                    description=f"{matched_actions.app_name}: "
                    + "; ".join(f"{a.display_name}: {a.description}" for a in asked),
                    read_only=None,
                    arguments=payload,
                ),
            )

    def _auto_approve(
        self,
        ctx: SessionContext,
        matched_actions: AllMatchedActions,
        payload: dict[str, Any],
    ) -> UUID | None:
        """Ask the Auto Approve Model about the request in the caller's worker
        thread. A safe request gets an approved row, whose ID this returns.
        None for each other answer and each failure."""
        if "body_bytes" in payload:
            # The model cannot read a body that the card does not show.
            return None
        asked = [a for a in matched_actions.actions if a.policy is ActionPolicy.ASK]
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(ctx.tenant_id)
        # The model's usage counts for the user who runs the command.
        user_token = CURRENT_USER_ID_CONTEXTVAR.set(str(ctx.user_id))
        try:
            with get_session_with_tenant(tenant_id=ctx.tenant_id) as db:
                chat_session = get_chat_session_for_user(
                    db, ctx.session_id, ctx.user_id
                )
                if chat_session is None:
                    # A deleted chat: its record mode is unknown, so the
                    # model never reads the request.
                    return None
                record_mode = chat_session.incognito_record_mode
            # The trace processors read the chat's record mode.
            mode_token = CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.set(
                record_mode.value if record_mode else None
            )
            try:
                decision = self._decide(
                    ctx, matched_actions, payload, asked, record_mode
                )
            finally:
                CURRENT_INCOGNITO_RECORD_MODE_CONTEXTVAR.reset(mode_token)
            if decision.verdict is not AutoApprovalVerdict.SAFE:
                return None
            with get_session_with_tenant(tenant_id=ctx.tenant_id) as db:
                row = action_approval.insert_action_approval(
                    db,
                    chat_session_id=ctx.session_id,
                    command_id=ctx.chat_command_id,
                    actions=[
                        a.model_dump(mode="json") for a in matched_actions.actions
                    ],
                    app_name=matched_actions.app_name,
                    payload=payload,
                    integration_id=matched_actions.target.integration_id,
                    decision=ApprovalDecision.APPROVED,
                    decided_via=ApprovalDecidedVia.AUTO_MODEL,
                    decision_reason=decision.reason,
                )
                approval_id = row.approval_id
                db.commit()
        except Exception:
            logger.exception(
                "approval_auto_error tenant=%s session=%s app_name=%r action_type=%s",
                ctx.tenant_id,
                short_log_id(ctx.session_id),
                matched_actions.app_name,
                matched_actions.governing_action.action_type,
            )
            return None
        finally:
            CURRENT_USER_ID_CONTEXTVAR.reset(user_token)
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
        logger.info(
            "approval_decided " + APPROVAL_DECIDED_FIELDS,
            *approval_decided_args(
                ctx,
                approval_id,
                matched_actions,
                decision=ApprovalDecision.APPROVED.value,
                wake="-",
                source=ApprovalDecidedVia.AUTO_MODEL.value,
            ),
        )
        return approval_id

    async def _save_parked_approval(
        self,
        ctx: SessionContext,
        matched_actions: AllMatchedActions,
        payload: dict[str, Any],
    ) -> UUID:
        """Saves the row off the event loop and parks it. A cancel still
        waits for the save, so it can end the saved row."""
        persisted = asyncio.ensure_future(
            asyncio.to_thread(self._persist_approval_row, ctx, matched_actions, payload)
        )
        try:
            approval_id = await asyncio.shield(persisted)
        except asyncio.CancelledError:
            # A failed save leaves no row to end.
            with contextlib.suppress(Exception):
                await self._end_cancelled_row(await persisted, ctx.tenant_id)
            raise
        if self._draining:
            # The drain's snapshot missed this row: end it and wake its wait.
            await asyncio.to_thread(
                self._terminalize_after_unhandled_error, approval_id, ctx.tenant_id
            )
        self._parked.add(ctx.tenant_id, approval_id)
        return approval_id

    async def _end_cancelled_row(self, approval_id: UUID, tenant_id: str) -> None:
        try:
            await asyncio.to_thread(
                self._claim_expired_or_read_winner, approval_id, tenant_id
            )
        except Exception:
            logger.exception(
                "approval_cancel_claim_error approval=%s approval_id=%s",
                short_log_id(approval_id),
                full_log_id(approval_id),
            )

    def _persist_approval_row(
        self,
        ctx: SessionContext,
        matched_actions: AllMatchedActions,
        payload: dict[str, Any],
    ) -> UUID:
        """Commits the row and announces it to the chat. Runs off the event
        loop.

        Announce is best-effort: a miss degrades to the FE surfacing the card on
        the next `/live` refetch, so we don't fail the request. A chat
        command's row is announced to the call that waits on the command.
        """
        actions_payload = [a.model_dump(mode="json") for a in matched_actions.actions]
        with get_session_with_tenant(tenant_id=ctx.tenant_id) as db:
            row = action_approval.insert_action_approval(
                db,
                chat_session_id=ctx.session_id,
                command_id=ctx.chat_command_id,
                actions=actions_payload,
                app_name=matched_actions.app_name,
                payload=payload,
                integration_id=matched_actions.target.integration_id,
            )
            approval_id = row.approval_id
            db.commit()

        try:
            approval_cache.announce_approval(
                approval_id,
                ctx.chat_command_id,
                self._cache_factory(ctx.tenant_id),
            )
        except Exception as e:
            logger.warning(
                "approval_announce_error approval=%s error=%r approval_id=%s",
                short_log_id(approval_id),
                str(e),
                full_log_id(approval_id),
            )

        logger.info(
            "approval_requested tenant=%s sandbox=%s session=%s approval=%s "
            "app_name=%r integration=%s action_type=%s action_count=%s "
            "proxy_instance=%s session_id=%s approval_id=%s",
            ctx.tenant_id,
            sandbox_log_label(ctx),
            short_log_id(ctx.session_id),
            short_log_id(approval_id),
            matched_actions.app_name,
            matched_actions.target.integration_id,
            matched_actions.governing_action.action_type,
            len(matched_actions.actions),
            self._proxy_instance_id,
            full_log_id(ctx.session_id),
            full_log_id(approval_id),
        )
        return approval_id

    async def _await_decision(
        self,
        approval_id: UUID,
        ctx: SessionContext,
        matched_actions: AllMatchedActions,
    ) -> ApprovalDecision:
        """Parks on the wake channel; claims EXPIRED on timeout. `request`
        ends the row on a cancel and removes the parked entry."""
        cache = self._cache_factory(ctx.tenant_id)
        decision = await approval_cache.wait_for_wake(
            approval_id, SANDBOX_APPROVAL_WAIT_TIMEOUT_SECONDS, cache
        )
        if decision is not None:
            logger.info(
                "approval_decided " + APPROVAL_DECIDED_FIELDS,
                *approval_decided_args(
                    ctx,
                    approval_id,
                    matched_actions,
                    decision=decision.value,
                    wake="received",
                    source="wake",
                ),
            )
            return decision
        resolved = await asyncio.to_thread(
            self._claim_expired_or_read_winner, approval_id, ctx.tenant_id
        )
        source = "timeout" if resolved == ApprovalDecision.EXPIRED else "db_winner"
        logger.info(
            "approval_decided " + APPROVAL_DECIDED_FIELDS,
            *approval_decided_args(
                ctx,
                approval_id,
                matched_actions,
                decision=resolved.value,
                wake="missed",
                source=source,
            ),
        )
        return resolved

    def _claim_expired_or_read_winner(
        self, approval_id: UUID, tenant_id: str
    ) -> ApprovalDecision:
        """
        Conditionally claims EXPIRED; If the API already wrote a decision,
        returns that winner instead so the caller forwards/rejects correctly.
        """
        with get_session_with_tenant(tenant_id=tenant_id) as db:
            claimed = action_approval.try_record_decision(
                db,
                approval_id=approval_id,
                decision=ApprovalDecision.EXPIRED,
            )
            if claimed is not None:
                db.commit()
                return ApprovalDecision.EXPIRED
            existing = action_approval.get_action_approval(db, approval_id)
            if existing is None or existing.decision is None:
                # FK cascade dropped the row (chat session deleted).
                # Treat as expired so the upstream call is rejected.
                logger.error(
                    "approval_row_missing tenant=%s approval=%s approval_id=%s",
                    tenant_id,
                    short_log_id(approval_id),
                    full_log_id(approval_id),
                )
                return ApprovalDecision.EXPIRED
            return existing.decision

    def _rejected_by_policy(self, approval_id: UUID, tenant_id: str) -> bool:
        """A rejection that the policy wrote, not the user: the action became
        blocked or its integration was removed while the row waited."""
        with get_session_with_tenant(tenant_id=tenant_id) as db:
            row = action_approval.get_action_approval(db, approval_id)
            return row is not None and row.decided_via is ApprovalDecidedVia.POLICY

    def _write_response_for_decision(
        self, flow: http.HTTPFlow, decision: ApprovalDecision
    ) -> None:
        if decision == ApprovalDecision.APPROVED:
            return
        code = (
            SandboxProxyError.USER_REJECTED
            if decision == ApprovalDecision.REJECTED
            else SandboxProxyError.NOT_AUTHORIZED
        )
        flow.response = http_403(code)

    def _dispatch_injection_or_block(
        self,
        flow: http.HTTPFlow,
        *,
        sandbox: ResolvedSandbox,
        matched_actions: AllMatchedActions | None,
        protocol_target: GatedTarget | None = None,
    ) -> InjectionOutcome:
        """Runs the credential dispatcher; Fails closed with a 403 on BLOCKED."""
        result = self._credential_dispatcher.apply(
            flow,
            InjectionContext(
                sandbox=sandbox,
                matched_actions=matched_actions,
                protocol_target=protocol_target,
            ),
        )
        if result.outcome is InjectionOutcome.BLOCKED:
            flow.response = http_403(
                SandboxProxyError.CREDENTIAL_ERROR, detail=result.block_detail
            )
        return result.outcome

    def _terminalize_after_unhandled_error(
        self, approval_id: UUID, tenant_id: str
    ) -> None:
        """Claims EXPIRED + wakes the parked BLPOP after an exception.

        For when the request hook fails after the row is committed but before a
        decision is recorded. Each step swallows its own errors so cleanup can't
        mask the original exception.
        """
        try:
            decision = self._claim_expired_or_read_winner(approval_id, tenant_id)
        except Exception:
            logger.exception(
                "approval_terminalize_error tenant=%s approval=%s "
                "operation=%s approval_id=%s",
                tenant_id,
                short_log_id(approval_id),
                "db",
                full_log_id(approval_id),
            )
            return
        try:
            approval_cache.send_wake(
                approval_id, decision, self._cache_factory(tenant_id)
            )
        except Exception:
            logger.exception(
                "approval_terminalize_error tenant=%s approval=%s "
                "operation=%s approval_id=%s",
                tenant_id,
                short_log_id(approval_id),
                "wake",
                full_log_id(approval_id),
            )

    # ------------------------------------------------------------------
    # SIGTERM drain
    # ------------------------------------------------------------------

    async def drain_inflight(self) -> None:
        """Drains parked approvals on SIGTERM, bounded by caller.

        Two best-effort phases:
        1. Terminalize each parked approval (claim EXPIRED or read the
           winner) and wake its parked BLPOP.
        2. `asyncio.wait` on tracked `request()` tasks so they return to
           mitmproxy before the caller tears down connections.
        """
        self._draining = True
        for tenant_id, approval_ids in self._parked.snapshot():
            cache = self._cache_factory(tenant_id)
            for approval_id in approval_ids:
                try:
                    decision = self._claim_expired_or_read_winner(
                        approval_id, tenant_id
                    )
                    approval_cache.send_wakes([approval_id], decision, cache)
                    if decision == ApprovalDecision.EXPIRED:
                        logger.info(
                            "drain_expired tenant=%s approval=%s approval_id=%s",
                            tenant_id,
                            short_log_id(approval_id),
                            full_log_id(approval_id),
                        )
                    else:
                        logger.info(
                            "drain_forwarded tenant=%s approval=%s "
                            "decision=%s approval_id=%s",
                            tenant_id,
                            short_log_id(approval_id),
                            decision.value,
                            full_log_id(approval_id),
                        )
                except Exception as e:
                    logger.warning(
                        "drain_error tenant=%s approval=%s error=%r approval_id=%s",
                        tenant_id,
                        short_log_id(approval_id),
                        str(e),
                        full_log_id(approval_id),
                    )

        # Exclude self so we don't deadlock if drain ever ends up registered in
        # the inflight set.
        self_task = asyncio.current_task()
        pending = [t for t in self._inflight_tasks if t is not self_task]
        if pending:
            logger.info("drain_wait requests=%s", len(pending))
            await asyncio.wait(pending)

    # --------------------------------------------------------------------------
    # internal helpers
    # --------------------------------------------------------------------------

    async def _bind_signed_identity(self, flow: http.HTTPFlow) -> bool:
        """Verify the relay's signed header and bind it to the client connection.

        Only the connection's first request (CONNECT or plain HTTP) can bind;
        requests inside a tunnel use the CONNECT's identity. Returns False if
        the flow was rejected; never falls back to IP identity after a bad token.
        Without a verifier (pod runtime) this is a no-op.
        """
        verifier = self._signed_identity
        if verifier is None:
            return True
        conn_id = flow.client_conn.id
        if conn_id in self._conn_signed_sandboxes:
            return True
        if flow.request.method != "CONNECT" and conn_id in self._conn_connect_origins:
            return True
        token = parse_signed_identity_header(
            flow.request.headers.get("Proxy-Authorization")
        )
        if token is None:
            self._conn_unsigned.add(conn_id)
            return True
        if conn_id in self._conn_unsigned:
            logger.warning(
                "identity_signed_rejected reason=after_unsigned_request host=%s",
                flow.request.host,
            )
            flow.response = http_403(SandboxProxyError.UNIDENTIFIED_SANDBOX)
            return False
        sandbox = await asyncio.to_thread(
            self._verify_signed_identity, verifier, flow, token
        )
        if sandbox is None:
            return False
        self._conn_signed_sandboxes[conn_id] = sandbox
        if flow.request.method != "CONNECT":
            self._conn_signed_plain_flow[conn_id] = flow.id
        return True

    def _verify_signed_identity(
        self, verifier: SignedIdentityVerifier, flow: http.HTTPFlow, token: str
    ) -> ResolvedSandbox | None:
        src_ip = source_ip(flow.client_conn.peername) or "-"
        try:
            claims, owner = verifier.verify(token)
        except SignedIdentityError as error:
            reason = error.reason.value
        except Exception:
            # A DB or cache blip can't be allowed to grant egress.
            logger.exception("identity_signed_error src_ip=%s", src_ip)
            reason = "internal_error"
        else:
            logger.debug(
                "identity_signed_verified tenant=%s sandbox=%s node=%s "
                "generation=%s src_ip=%s",
                claims.tenant_id,
                claims.sandbox_id,
                claims.node_id,
                claims.generation,
                src_ip,
            )
            return ResolvedSandbox(
                sandbox_id=claims.sandbox_id,
                user_id=owner,
                tenant_id=claims.tenant_id,
                sandbox_name=f"vm-{claims.sandbox_id}",
                sandbox_ip=src_ip,
            )
        logger.warning(
            "identity_signed_rejected reason=%s src_ip=%s host=%s",
            reason,
            src_ip,
            flow.request.host,
        )
        flow.response = http_403(SandboxProxyError.UNIDENTIFIED_SANDBOX)
        return None

    def _session_hint(self, flow: http.HTTPFlow) -> str | None:
        """The relay's session hint header; the pod runtime has no relay."""
        if self._signed_identity is None:
            return None
        return flow.request.headers.get(SESSION_HINT_HEADER)

    def _resolve_sandbox(self, flow: http.HTTPFlow) -> ResolvedSandbox | None:
        """Identify the peer before accepting HTTP requests or CONNECT tunnels."""
        conn_id = flow.client_conn.id
        signed = self._conn_signed_sandboxes.get(conn_id)
        if signed is not None:
            plain_flow = self._conn_signed_plain_flow.get(conn_id)
            if plain_flow is None or plain_flow == flow.id:
                return signed
            logger.warning(
                "identity_signed_connection_reused tenant=%s sandbox=%s host=%s",
                signed.tenant_id,
                sandbox_log_label(signed),
                flow.request.host,
            )
            flow.response = http_403(SandboxProxyError.UNIDENTIFIED_SANDBOX)
            return None
        if (
            self._signed_identity is not None
            and parse_signed_identity_header(
                flow.request.headers.get("Proxy-Authorization")
            )
            is not None
        ):
            # A signed header that did not bind was rejected; never use the IP.
            flow.response = http_403(SandboxProxyError.UNIDENTIFIED_SANDBOX)
            return None

        src_ip = source_ip(flow.client_conn.peername)
        if src_ip is None:
            # mitmproxy peername returned no usable IP -- should never happen
            # over real TCP. Log loudly so a stuck NAT or transport-mode mishap
            # doesn't read as "everything just 403's silently".
            peer = flow.client_conn.peername
            peer_label = "-" if peer is None else ":".join(str(part) for part in peer)
            logger.warning(
                "identity_missing_src_ip host=%s peer=%s",
                flow.request.host,
                peer_label,
            )
            flow.response = http_403(SandboxProxyError.UNIDENTIFIED_SANDBOX)
            return None

        try:
            sandbox: ResolvedSandbox | None = self._identity.resolve_sandbox(src_ip)
        except Exception:
            # A DB blip can't be allowed to grant ungated egress.
            logger.exception(
                "identity_error src_ip=%s host=%s",
                src_ip,
                flow.request.host,
            )
            flow.response = http_403(SandboxProxyError.UNIDENTIFIED_SANDBOX)
            return None
        if sandbox is None:
            # Source IP isn't in the lookup cache. Two common causes:
            # (1) Container died + evicted before its last request drained.
            # (2) Deployment-shape SNAT masks the sandbox's real bridge IP (e.g.
            # proxy outside the sandbox bridge).
            logger.warning(
                "identity_unknown_sandbox src_ip=%s host=%s",
                src_ip,
                flow.request.host,
            )
            flow.response = http_403(SandboxProxyError.UNIDENTIFIED_SANDBOX)
            return None

        return sandbox

    def _resolve_gated_session(
        self, flow: http.HTTPFlow, sandbox: ResolvedSandbox, tag: str | None
    ) -> tuple[UUID, UUID, int] | None:
        """Resolves the originating chat, chat VM command and the command's
        agent from the Proxy-Authorization tag.

        Returns None (caller fails closed) if the tag is absent, malformed,
        doesn't resolve to one of this user's sessions, or its command has
        no agent. DB errors propagate to
        the caller, which also fails closed.
        """
        if tag is None:
            logger.warning(
                "session_missing tenant=%s sandbox=%s host=%s",
                sandbox.tenant_id,
                sandbox_log_label(sandbox),
                flow.request.host,
            )
            return None
        try:
            tagged_id, command_id, secret = parse_session_tag(tag)
        except ValueError:
            logger.warning(
                "session_malformed tenant=%s sandbox=%s host=%s",
                sandbox.tenant_id,
                sandbox_log_label(sandbox),
                flow.request.host,
            )
            return None
        # A chat ID alone is no proof: a process can learn another chat's ID.
        cache = self._cache_factory(sandbox.tenant_id)
        registered = approval_cache.command_is_registered(
            command_id, tagged_id, secret, cache
        )
        # A command with no agent key has no agent whose policies apply.
        agent_id = (
            approval_cache.command_agent(command_id, cache) if registered else None
        )
        exact = (
            self._identity.resolve_chat_session(
                tagged_id, sandbox.user_id, sandbox.tenant_id
            )
            if agent_id is not None
            else None
        )
        if exact is None or agent_id is None:
            # Stale, foreign, or tampered tag. Fail closed — do not guess.
            logger.warning(
                "session_unverified tenant=%s sandbox=%s session=%s host=%s",
                sandbox.tenant_id,
                sandbox_log_label(sandbox),
                short_log_id(tagged_id),
                flow.request.host,
            )
            return None
        logger.debug(
            "session_verified tenant=%s sandbox=%s session=%s host=%s",
            sandbox.tenant_id,
            sandbox_log_label(sandbox),
            short_log_id(exact),
            flow.request.host,
        )
        return exact, command_id, agent_id

    def _extract_session_tag(self, flow: http.HTTPFlow) -> str | None:
        """The originating session tag, or None.

        HTTPS: cached from the CONNECT in `http_connect`. HTTP: read off the
        request directly, since there's no CONNECT to carry the header.
        """
        conn_id = getattr(flow.client_conn, "id", None)  # ods: ignore[getattr]
        cached = self._conn_session_tags.get(conn_id) if conn_id else None
        # The relay moves the proxy-URL userinfo into the hint header; pod
        # sandboxes still send it as basic auth.
        direct = self._session_hint(flow) or _parse_proxy_auth_username(
            flow.request.headers.get("Proxy-Authorization")
        )
        return cached or direct


def parse_session_tag(tag: str) -> tuple[UUID, UUID, str]:
    """The chat session, command and secret of a tag
    `<chat session>.<command hex>.<secret>` (`daemon_harness.py:command_proxy_user`).
    Raises ValueError for a malformed tag."""
    session, command, secret = tag.split(".")
    if not secret:
        raise ValueError("session tag has no secret")
    return UUID(session), UUID(command), secret


# The CLI reads a stream line of at most 1 MiB, and the card is one line.
_CARD_BODY_MAX_BYTES = 64 * 1024


def _approval_payload(
    flow: http.HTTPFlow, matched_actions: AllMatchedActions
) -> dict[str, Any]:
    """What the card shows: the method, origin and path, since one app can
    send to several hosts, and the size of a body it does not show."""
    request = flow.request
    host = f"[{request.host}]" if ":" in request.host else request.host
    payload: dict[str, Any] = {
        "method": request.method,
        "origin": f"{request.scheme}://{url.hostport(request.scheme, host, request.port)}",
        "path": request.path,
    }
    raw_bytes = len(flow.request.raw_content or b"")
    # The size check runs on the event loop: a body far over the budget is
    # not encoded. Its JSON is at least about half as long as the raw body.
    body = (
        matched_actions.payload
        if matched_actions.payload and raw_bytes <= 2 * _CARD_BODY_MAX_BYTES
        else None
    )
    if body and _storable_preview(body):
        payload["body"] = body
    elif raw_bytes:
        payload["body_bytes"] = raw_bytes
    return payload


def _storable_preview(body: dict[str, Any]) -> bool:
    """The body fits the card and Postgres JSONB takes it: no NaN or
    Infinity, no NUL and no unpaired surrogate."""
    try:
        # Postgres JSONB has no NaN or Infinity.
        text = json.dumps(body, ensure_ascii=False, allow_nan=False)
    except ValueError:
        return False
    if len(text.encode("utf-8", "surrogatepass")) > _CARD_BODY_MAX_BYTES:
        return False
    # JSON escapes a NUL as \u0000, which JSONB refuses.
    if "\\u0000" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _auto_only(matched_actions: AllMatchedActions) -> bool:
    """Each action that asks is Auto, so the Auto Approve Model can approve
    the request."""
    asked = [a for a in matched_actions.actions if a.policy is ActionPolicy.ASK]
    return bool(asked) and all(a.auto for a in asked)


def _approval_needs_tool(matched_actions: AllMatchedActions) -> http.Response:
    return http_403(
        SandboxProxyError.APPROVAL_NEEDS_TOOL, detail=_chat_tool_hint(matched_actions)
    )


def _chat_tool_hint(matched_actions: AllMatchedActions) -> str:
    """Which chat tools send the refused proxied request with an approval
    card."""
    target = matched_actions.target
    if target.kind is IntegrationKind.MCP:
        return f"Use the tool of {target.app_name} for this action."
    asked = [
        action.action_type
        for action in matched_actions.actions
        if action.policy is ActionPolicy.ASK
    ]
    # The names that ApiKindHandler.build_chat_tools gives. A best effort: a
    # turn where two tools share a name gives each a hash (model_tool_names).
    # An API app has no chat tool for the other-request action.
    tools = [
        model_tool_name(target.app_name, key)
        for key in asked
        if key != OTHER_REQUEST_ACTION_KEY
    ]
    if not tools:
        return f"{target.app_name} has no tool for this request."
    if len(tools) == 1:
        return f"For {target.app_name}, call: {tools[0]}."
    # Each tool sends one action, e.g. one GraphQL root field.
    return (
        f"For {target.app_name}, split the request: one call of each of "
        f"{', '.join(tools)}."
    )


# ------------------------------------------------------------------------------
# Proxy-Authorization parsing
# ------------------------------------------------------------------------------


def _parse_proxy_auth_username(header_value: str | None) -> str | None:
    """Extracts the basic-auth username from a `Proxy-Authorization` header.

    The chat VM command's proxy URL carries the session tag as the username
    and a placeholder password (`daemon_harness.py:command_proxy_user`).
    Never raises.
    """
    if not header_value:
        return None
    parts = header_value.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "basic":
        return None
    try:
        decoded = base64.b64decode(parts[1], validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    username = decoded.split(":", 1)[0]
    return username or None
