"""Open and answer chat tool calls that wait for the user's approval.

Tool construction materializes each tool's action policy: a tool whose policy
asks carries a `ToolApprovalScope`, and the runtime gates its calls. A
built-in tool carries a scope with no integration (`onyx:<operation>`), and no
policy blocks it. The store of the run that calls, the root's or a
subagent's, asks the tool what the call's card shows
(`Tool.approval_details`; a call that needs no approval runs) and opens each
request here (`ChatRunStore.request_approval`). The request row holds what the
card shows. A run whose waits are all on people, on its requests or on runs
that wait the same way, hands off: its checkpoint is saved and its pod is
free. The user decides through the decision API, which saves the decision;
once no request of the response waits, dispatch resumes the run on any pod
(`ChatRunStore.resume`), which answers each waiting call from its saved
decision. The user's Stop of a live
turn saves a rejection of the requests that the turn's runs wait on and
gives it to those runs (`ChatRunStore.reject_waiting_inputs`). The store
closes the requests of a run that ends when it releases the run. A saved
request gives the same answer to its call, and to its record in the saved
response.

A tool whose policy is Auto asks the Auto Approve Model first
(`chat/auto_approval.py`). The store saves a call that the model finds safe
as an approved request (`record_auto_approval`), and the call runs. Each
other call asks, or is refused in a run with no approver. A usage-only
incognito run has no store and saves nothing (`StorelessAutoApprovals`).
"""

from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, JsonValue
from sqlalchemy.orm import Session

from onyx.agents.agent_coordination import ToolApprovals
from onyx.agents.runtime import Run
from onyx.agents.tool_execution import UNAVAILABLE_CALL_MESSAGE, cannot_ask_result
from onyx.agents.tools import (
    HumanToolAnswer,
    InputDecision,
    InputMode,
    PendingToolInput,
    ToolProgress,
)
from onyx.chat.auto_approval import AutoApprovalClientFactory, decide_auto_approval
from onyx.chat.models import (
    AutoApprovalCall,
    AutoApprovalVerdict,
    SavedToolApproval,
    ToolApprovalDenial,
    ToolAutoApproval,
)
from onyx.chat.response import tool_arguments_for_display
from onyx.chat.tool_questions import unanswerable_form_result
from onyx.db.approval_request import (
    approval_scope,
    create_approval_request__no_commit,
    lock_session_grants__no_commit,
    record_approval_decision__no_commit,
)
from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.enums import ApprovalDecidedVia, ApprovalDecision
from onyx.db.integration import get_integration_action, get_integration_by_id
from onyx.db.integration_policy import (
    get_session_granted_actions,
    get_session_granted_builtin_actions,
)
from onyx.db.models import ApprovalRequest
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import EffectivePolicy
from onyx.integrations.policy import (
    ApprovalRecheck,
    action_always_asks,
    current_chat_action_policies,
    recheck_approval,
)
from onyx.llm.models import ToolCall, ToolResult
from onyx.server.features.action_policies.models import ApprovalChoice
from onyx.server.query_and_chat.command_approvals import saved_answer_or_conflict
from onyx.tools.interface import Tool
from onyx.tools.models import (
    ToolApprovalDetails,
    ToolApprovalScope,
    ToolOptions,
)
from onyx.tools.tool_implementations.question.models import FormRequest
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR


def open_tool_approval(
    *,
    tenant_id: str,
    chat_session_id: UUID,
    response_id: int,
    user_id: UUID,
    tool_call_id: str,
    tool_name: str,
    details: ToolApprovalDetails,
    arguments: dict[str, JsonValue],
    scope: ToolApprovalScope,
    can_wait: bool,
) -> PendingToolInput | ToolResult | None:
    """A request for the call to wait for, an error result for a call that
    cannot run or wait, or None when a session grant approves the action.
    `arguments` are the call's, as its card shows them when the details give
    no payload. Without `can_wait` (a run that no person can answer), a call
    that a grant does not approve gets the cannot-ask result.

    `tool_call_id` is the call of the response's step that the request
    belongs to: the call that waits, or the call whose tool made it."""
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        lock_session_grants__no_commit(db_session, chat_session_id)
        # A plugin hook that asks to confirm the call needs the user's
        # decision on this call, not a grant for the chat.
        can_approve_for_chat = details.ask_reason is None and not action_always_asks(
            db_session, scope.integration_action_id, scope.builtin_action
        )
        granted = (
            scope.builtin_action
            in get_session_granted_builtin_actions(db_session, chat_session_id)
            if scope.builtin_action is not None
            else scope.integration_id is not None
            and scope.integration_action_id
            in get_session_granted_actions(
                db_session, chat_session_id, scope.integration_id
            )
        )
        if can_approve_for_chat and granted:
            # A grant does not outlast a policy that now blocks the action.
            if not action_now_blocked(
                db_session,
                scope=scope,
                user_id=user_id,
                chat_session_id=chat_session_id,
            ):
                return None
            return disabled_result(details.display_name or tool_name)
        # An action deleted since the turn built its tool takes no request.
        if (
            scope.integration_action_id is not None
            and get_integration_action(scope.integration_action_id, db_session) is None
        ):
            return disabled_result(details.display_name or tool_name)
        if not can_wait:
            return cannot_ask_result(tool_name)
        # The live card and the saved request show the same arguments: the
        # call's after its tool prepared them, not the model's.
        shown_arguments = arguments if details.payload is None else details.payload
        approval_id = create_approval_request__no_commit(
            db_session,
            chat_session_id=chat_session_id,
            chat_message_id=response_id,
            scope=scope,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            display_name=details.display_name,
            arguments=shown_arguments,
            reason=details.ask_reason,
        )
        integration = (
            get_integration_by_id(scope.integration_id, db_session)
            if scope.integration_id is not None
            else None
        )
        app_name = integration.name if integration is not None else None
        db_session.commit()
    return PendingToolInput(
        request_id=str(approval_id),
        prompt=f"Allow {tool_name} to run?"
        + (f" {details.ask_reason}" if details.ask_reason else ""),
        mode=InputMode.EXECUTE,
        display_name=details.display_name,
        display_arguments=shown_arguments,
        app_name=app_name,
        can_approve_for_chat=can_approve_for_chat,
        reason=details.ask_reason,
    )


def record_auto_approval(
    *,
    tenant_id: str,
    chat_session_id: UUID,
    response_id: int,
    user_id: UUID,
    tool_call_id: str,
    call: ToolCall,
    details: ToolApprovalDetails,
    arguments: dict[str, JsonValue],
    scope: ToolApprovalScope,
    reason: str | None,
) -> ToolProgress | ToolResult | None:
    """Save the Auto Approve Model's approval of `call` as a decided request,
    and give the progress that shows it on the call's card. An error result
    when the current policies block the action, and None when the action
    asks now, so the call asks as Ask does. `tool_call_id` is as for
    `open_tool_approval`."""
    with get_session_with_tenant(tenant_id=tenant_id) as db_session:
        policy = current_auto_policy(
            db_session, scope=scope, user_id=user_id, chat_session_id=chat_session_id
        )
        if policy is EffectivePolicy.BLOCKED:
            return disabled_result(call.name)
        if policy is EffectivePolicy.ASK:
            return None
        shown = arguments if details.payload is None else details.payload
        approval_id = create_approval_request__no_commit(
            db_session,
            chat_session_id=chat_session_id,
            chat_message_id=response_id,
            scope=scope,
            tool_call_id=tool_call_id,
            tool_name=call.name,
            display_name=details.display_name,
            arguments=shown,
            auto_approved=True,
            auto_approval_reason=reason,
        )
        integration = (
            get_integration_by_id(scope.integration_id, db_session)
            if scope.integration_id is not None
            else None
        )
        app_name = integration.name if integration is not None else None
        db_session.commit()
    return ToolProgress(
        details=ToolAutoApproval(
            approval_id=str(approval_id),
            tool_call_id=call.id,
            tool_name=call.name,
            display_name=details.display_name,
            arguments=shown,
            app_name=app_name,
            reason=reason,
        )
    )


def gated_tool(tool: object) -> tuple[Tool, ToolApprovalScope]:
    """The tool that `ToolApprovals.request_approval` gets, which
    `Tool.approval_tool` gave, and its approval scope."""
    if not isinstance(tool, Tool) or tool.approval is None:
        raise TypeError(f"Not a gated tool: {tool!r}")
    return tool, tool.approval


class StorelessAutoApprovals(ToolApprovals):
    """The approvals of a run with no run store (a usage-only incognito
    chat). Nothing can wait and nothing is saved, so the Auto Approve Model
    alone decides an Auto call: a safe call runs with no saved request, and
    each other gated call is refused."""

    def __init__(
        self,
        *,
        tenant_id: str,
        user_id: UUID,
        chat_session_id: UUID,
        auto_approval_llm: AutoApprovalClientFactory,
        tool_options: ToolOptions | None,
    ) -> None:
        self._tenant_id = tenant_id
        # The turn's options: this chat saves none.
        self._tool_options = tool_options
        self._user_id = user_id
        self._chat_session_id = chat_session_id
        self._auto_approval_llm = auto_approval_llm

    def request_approval(
        self,
        run: Run,
        tool_call: ToolCall,
        nested_call: ToolCall | None,
        tool: object,
    ) -> ToolResult | ToolProgress | None:
        tool, scope = gated_tool(tool)
        call = nested_call or tool_call
        details = tool.approval_details(call.arguments, run_id=run.id, call_id=call.id)
        if details is None:
            return None
        if not scope.auto:
            return cannot_ask_result(call.name)
        token = CURRENT_TENANT_ID_CONTEXTVAR.set(self._tenant_id)
        try:
            decision = decide_auto_approval(
                self._auto_approval_llm,
                AutoApprovalCall(
                    tool_name=call.name,
                    description=tool.description,
                    read_only=scope.read_only,
                    arguments=call.arguments,
                ),
            )
        finally:
            CURRENT_TENANT_ID_CONTEXTVAR.reset(token)
        if decision.verdict is not AutoApprovalVerdict.SAFE:
            return cannot_ask_result(call.name)
        with get_session_with_tenant(tenant_id=self._tenant_id) as db_session:
            policy = current_auto_policy(
                db_session,
                scope=scope,
                user_id=self._user_id,
                chat_session_id=self._chat_session_id,
                tool_options=self._tool_options,
            )
        if policy is EffectivePolicy.BLOCKED:
            return disabled_result(call.name)
        if policy is EffectivePolicy.ASK:
            return cannot_ask_result(call.name)
        arguments = tool_arguments_for_display(call)
        return ToolProgress(
            details=ToolAutoApproval(
                # Not saved: the ID only names the card's approval.
                approval_id=str(uuid4()),
                tool_call_id=call.id,
                tool_name=call.name,
                display_name=details.display_name,
                arguments=arguments if details.payload is None else details.payload,
                app_name=None,
                reason=decision.reason,
            )
        )

    def request_input(
        self,
        run: Run,  # noqa: ARG002
        tool_call: ToolCall,  # noqa: ARG002
        nested_call: ToolCall | None,  # noqa: ARG002
        request: BaseModel,
    ) -> ToolResult:
        """No one can answer a form in this run."""
        if not isinstance(request, FormRequest):
            raise TypeError(f"Unknown input request: {type(request).__name__}")
        return unanswerable_form_result(request.form)

    def withdraw_input(self, request: PendingToolInput) -> None:  # noqa: ARG002
        """No request is ever opened."""


def current_auto_policy(
    db_session: Session,
    *,
    scope: ToolApprovalScope,
    user_id: UUID,
    chat_session_id: UUID,
    tool_options: ToolOptions | None = None,
) -> EffectivePolicy:
    """The action's policy when the Auto Approve Model has answered, because
    an admin can change it while the model decides. Blocked when the
    integration is gone or turned off. No policy covers a built-in action.
    `tool_options` stands for the chat's saved options in a turn that saves
    none."""
    if scope.builtin_action is not None:
        return EffectivePolicy.AUTO
    policies = current_chat_action_policies(
        db_session,
        integration_id=scope.integration_id,
        action_ids=[scope.integration_action_id],
        user_id=user_id,
        chat_session_id=chat_session_id,
        tool_options=tool_options,
    )
    if policies is None:
        return EffectivePolicy.BLOCKED
    return policies.get(scope.integration_action_id, EffectivePolicy.ASK)


def action_now_blocked(
    db_session: Session,
    *,
    scope: ToolApprovalScope | None,
    user_id: UUID,
    chat_session_id: UUID,
) -> bool:
    """True when the current policies block the action for the chat's agent,
    or its action or integration is gone (``scope`` None) or turned off. No
    policy covers a built-in action."""
    if scope is None:
        return True
    if scope.builtin_action is not None:
        return False
    action_ids = [scope.integration_action_id]
    policies = current_chat_action_policies(
        db_session,
        integration_id=scope.integration_id,
        action_ids=action_ids,
        user_id=user_id,
        chat_session_id=chat_session_id,
    )
    return (
        recheck_approval(policies, action_ids, asked=action_ids)
        is ApprovalRecheck.BLOCKED
    )


def decide_tool_approval__no_commit(
    db_session: Session,
    approval: ApprovalRequest,
    choice: ApprovalChoice,
    user_id: UUID,
) -> tuple[
    Literal[ApprovalDecision.APPROVED, ApprovalDecision.REJECTED],
    ApprovalDecidedVia,
]:
    """Record `choice` on a request that the caller loaded for its owner. The
    caller commits, then resumes the response with
    `dispatch_pending_chat_messages`."""
    if choice == ApprovalChoice.APPROVE_COMMAND:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "A tool call has no command to approve for"
        )
    # An action that asks each time, or a call a plugin hook asked about,
    # takes a chat approval as a single one.
    if choice == ApprovalChoice.APPROVE_SESSION and (
        approval.reason is not None
        or action_always_asks(
            db_session, approval.integration_action_id, approval.builtin_action
        )
    ):
        choice = ApprovalChoice.APPROVE_ONCE
    if approval.decision is None or choice.upgrades(
        approval.decision, approval.decided_via
    ):
        record_approval_decision__no_commit(
            db_session,
            approval,
            *choice.outcome(
                blocked=action_now_blocked(
                    db_session,
                    scope=approval_scope(approval),
                    user_id=user_id,
                    chat_session_id=approval.chat_session_id,
                )
            ),
        )
    db_session.refresh(approval)
    # A saved answer also comes from an earlier attempt, a session grant from
    # another request, or a concurrent decision.
    return saved_answer_or_conflict(choice, approval.decision, approval.decided_via)


def disabled_result(display_name: str) -> ToolResult:
    """The result of a call whose action the policies now disable. It names
    the action as its approval card does: the model may quote it to the user,
    and the internal tool name (mcp__<app>__<action>) means less to them."""
    return ToolResult(
        content=f'"{display_name}" is blocked, so this call did not run.',
        is_error=True,
        metadata=ToolApprovalDenial(outcome="disabled"),
    )


def tool_answer(
    approval_id: UUID, approval: SavedToolApproval | None
) -> HumanToolAnswer:
    """The answer that a decided request gives the call that waits for it.
    None is a request whose row was deleted, such as with its chat;
    it and a request that ended undecided give the call no tool."""
    request_id = str(approval_id)
    if approval is None or approval.decision == ApprovalDecision.EXPIRED:
        return HumanToolAnswer(
            request_id=request_id,
            decision=InputDecision.DENY,
            result=ToolResult(
                content=UNAVAILABLE_CALL_MESSAGE,
                is_error=True,
                metadata=ToolApprovalDenial(outcome="disabled"),
            ),
        )
    name = approval.display_name or approval.tool_name
    if approval.decision == ApprovalDecision.APPROVED:
        return HumanToolAnswer(
            request_id=request_id,
            decision=InputDecision.APPROVE,
            standing=approval.decided_via == ApprovalDecidedVia.SESSION_GRANT,
        )
    if approval.decided_via == ApprovalDecidedVia.POLICY:
        result = disabled_result(name)
    else:
        result = ToolResult(
            content=f'The user rejected "{name}", so it did not run.',
            is_error=True,
            metadata=ToolApprovalDenial(outcome="rejected"),
        )
    return HumanToolAnswer(
        request_id=request_id, decision=InputDecision.DENY, result=result
    )


def ended_answer(approval: SavedToolApproval) -> HumanToolAnswer | None:
    """How a request ended for its call: the answer of its decision, or None
    when its call stopped waiting first (undecided, or EXPIRED)."""
    if approval.decision in (None, ApprovalDecision.EXPIRED):
        return None
    return tool_answer(approval.id, approval)
