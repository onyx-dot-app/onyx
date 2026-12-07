import { apiFetch } from "@/api/client";
import type { ChatStream } from "@/chat/interfaces";
import type { ApprovalDecision } from "@/chat/toolApprovals";

export interface ApprovalDecisionResponse {
  approval_id: string;
  decision: "APPROVED" | "REJECTED";
  decided_via: "USER" | "SESSION_GRANT" | "POLICY" | "COMMAND_GRANT";
  continuation: ChatStream | null;
}

export function postApprovalDecision(
  approvalId: string,
  decision: ApprovalDecision,
): Promise<ApprovalDecisionResponse> {
  return apiFetch<ApprovalDecisionResponse>(
    `/chat/approvals/${encodeURIComponent(approvalId)}/decision`,
    { method: "POST", body: { decision } },
  );
}
