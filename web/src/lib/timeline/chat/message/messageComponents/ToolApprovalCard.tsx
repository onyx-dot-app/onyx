"use client";

import { memo, useState } from "react";
import { useTranslations } from "next-intl";
import { cn } from "@opal/utils";
import { Button } from "@opal/components";
import { SvgSparkle } from "@opal/icons";
import { Content, Section, toast } from "@opal/layouts";
import { getModelIcon } from "@/lib/languageModels/utils";
import type { MultiModelResponse } from "@/lib/timeline/chat/message/types";
import {
  useNudgedCard,
  useToolApprovalAutoForChat,
  useToolApprovalDecision,
} from "@/lib/chat/hooks";
import type { ToolApproval } from "@/lib/chat/toolApprovals";
import { isScheduledTaskApproval } from "@/lib/scheduledTasks/approval";
import ApprovalCard from "@/sections/approvals/ApprovalCard";
import PayloadView from "@/sections/approvals/PayloadView";
import ScheduledTaskApprovalCard from "@/sections/scheduledTasks/ScheduledTaskApprovalCard";
import { stripBidiControls } from "@onyx-ai/shared/utils";

interface ToolApprovalCardProps {
  approval: ToolApproval;
  /** The answer of a multi-model turn that made the request. */
  model?: Pick<MultiModelResponse, "provider" | "modelName" | "displayName">;
}

/** A chat tool call's approval request on the shared approval card. */
function ToolApprovalCard({ approval, model }: ToolApprovalCardProps) {
  const { request } = approval;
  const t = useTranslations("chat.messages.toolApproval");
  const {
    ref: cardRef,
    shaking,
    onAnimationEnd,
  } = useNudgedCard(request.approval_id);
  const decide = useToolApprovalDecision(request.approval_id);
  const autoForChat = useToolApprovalAutoForChat(request.approval_id);
  const [autoPending, setAutoPending] = useState(false);

  const agentRequest =
    request.agent_name === null
      ? undefined
      : t("agentRequest", {
          agent: request.agent_name,
          tool: request.display_name,
        });
  const sourceTitle = model?.displayName ?? agentRequest;

  return (
    <div
      ref={cardRef}
      data-testid="tool-approval-card"
      className={cn(shaking && "motion-safe:animate-shake")}
      onAnimationEnd={onAnimationEnd}
    >
      <Section gap={0.5} alignItems="stretch" height="auto">
        {approval.status === "pending" && sourceTitle && (
          <Content
            font="secondary-body"
            titleColor="text-03"
            icon={model && getModelIcon(model.provider, model.modelName)}
            title={sourceTitle}
            description={model && agentRequest}
          />
        )}
        {isScheduledTaskApproval(request.tool_name, request.arguments) ? (
          <ScheduledTaskApprovalCard
            task={request.arguments}
            toolName={request.tool_name}
            reason={request.reason}
            expiresAt={request.expires_at}
            status={approval.status}
            onDecide={decide}
          />
        ) : (
          <ApprovalCard
            actions={[{ id: request.tool_name, name: request.display_name }]}
            appName={request.app_name ?? undefined}
            body={<PayloadView payload={request.arguments} />}
            subtitle={
              approval.status === "autoApproved" && approval.reason
                ? t("autoApprovedReason", {
                    reason: stripBidiControls(approval.reason),
                  })
                : (request.reason ?? undefined)
            }
            expiresAt={request.expires_at}
            sessionScope={request.can_approve_for_command ? "command" : "chat"}
            canApproveForSession={
              request.can_approve_for_command === true ||
              request.can_approve_for_chat !== false
            }
            status={approval.status}
            onDecide={decide}
            footerStart={
              approval.status === "pending" &&
              request.can_auto_for_chat === true && (
                <Button
                  size="sm"
                  prominence="tertiary"
                  icon={SvgSparkle}
                  disabled={autoPending}
                  onClick={() => {
                    setAutoPending(true);
                    autoForChat()
                      .catch(() => toast.error(t("autoForChat.failed")))
                      .finally(() => setAutoPending(false));
                  }}
                >
                  {t("autoForChat.label")}
                </Button>
              )
            }
          />
        )}
      </Section>
    </div>
  );
}

// Callers rebuild approvals on every streamed packet; the request object,
// status and model stay the same until something changes.
export default memo(
  ToolApprovalCard,
  (prev, next) =>
    prev.approval.request === next.approval.request &&
    prev.approval.status === next.approval.status &&
    prev.approval.reason === next.approval.reason &&
    prev.model?.displayName === next.model?.displayName &&
    prev.model?.provider === next.model?.provider &&
    prev.model?.modelName === next.model?.modelName
);
