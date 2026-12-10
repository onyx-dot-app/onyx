/**
 * A user's decision on an approval request in chat.
 * "approve_command": only for an app request of a chat's VM command.
 */
export type ApprovalSubmitDecision =
  | "approve_once"
  | "approve_session"
  | "approve_command"
  | "reject";

/**
 * "approvedForSession": approved, along with later requests of the same action
 * in this chat or VM command. "autoApproved": the Auto Approve Model approved
 * it. "disabled": an approval found the action
 * disabled by a policy, so it did not run. "closed": nothing waits for
 * a decision any more, and the outcome is unknown.
 */
export type ApprovalStatus =
  | "pending"
  | "approved"
  | "approvedForSession"
  | "autoApproved"
  | "rejected"
  | "expired"
  | "disabled"
  | "closed";
