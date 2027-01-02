"use client";

import { memo } from "react";
import { cn } from "@opal/utils";
import type { MultiModelResponse } from "@/lib/timeline/chat/message/types";
import { useNudgedCard, useToolApprovalDecision } from "@/lib/chat/hooks";
import type { ToolApprovalRequest } from "@/app/app/services/streamingModels";
import { isPageRequestsApproval } from "@/lib/hostedPages/approval";
import { isScheduledTaskApproval } from "@/lib/scheduledTasks/approval";
import ApprovalCard from "@/sections/approvals/ApprovalCard";
import PayloadView from "@/sections/approvals/PayloadView";
import PageRequestsApprovalCard from "@/sections/hosted-pages/PageRequestsApprovalCard";
import ScheduledTaskApprovalCard from "@/sections/scheduledTasks/ScheduledTaskApprovalCard";

interface ToolApprovalCardProps {
  request: ToolApprovalRequest;
  /** The answer of a multi-model turn that made the request. */
  model?: Pick<MultiModelResponse, "provider" | "modelName" | "displayName">;
}

/** A chat tool call's waiting approval request on the shared approval card. */
function ToolApprovalCard({ request, model }: ToolApprovalCardProps) {
  const {
    ref: cardRef,
    shaking,
    onAnimationEnd,
  } = useNudgedCard(request.approval_id);
  const decide = useToolApprovalDecision(request.approval_id);

  // Who asks, when not the chat's own agent: a background subagent, or the
  // answer's model of a multi-model turn.
  const requester = request.agent_name ?? model?.displayName;

  return (
    <div
      ref={cardRef}
      data-testid="tool-approval-card"
      className={cn(shaking && "motion-safe:animate-shake")}
      onAnimationEnd={onAnimationEnd}
    >
      {isScheduledTaskApproval(request.tool_name, request.arguments) ? (
        <ScheduledTaskApprovalCard
          task={request.arguments}
          toolName={request.tool_name}
          reason={request.reason}
          requester={requester}
          expiresAt={request.expires_at}
          onDecide={decide}
        />
      ) : isPageRequestsApproval(request.tool_name, request.arguments) ? (
        <PageRequestsApprovalCard
          approval={request.arguments}
          toolName={request.tool_name}
          reason={request.reason}
          requester={requester}
          expiresAt={request.expires_at}
          onDecide={decide}
        />
      ) : (
        <ApprovalCard
          actions={[{ id: request.tool_name, name: request.display_name }]}
          appName={request.app_name ?? undefined}
          body={<PayloadView payload={request.arguments} />}
          subtitle={request.reason ?? undefined}
          requester={requester}
          expiresAt={request.expires_at}
          sessionScope={request.can_approve_for_command ? "command" : "chat"}
          canApproveForSession={
            request.can_approve_for_command === true ||
            request.can_approve_for_chat !== false
          }
          onDecide={decide}
        />
      )}
    </div>
  );
}

// Callers rebuild requests on every streamed packet; the request object and
// model stay the same until something changes.
export default memo(
  ToolApprovalCard,
  (prev, next) =>
    prev.request === next.request &&
    prev.model?.displayName === next.model?.displayName &&
    prev.model?.provider === next.model?.provider &&
    prev.model?.modelName === next.model?.modelName
);
