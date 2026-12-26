/**
 * A user's decision on an approval request in chat.
 * "approve_command": only for an app request of a chat's VM command.
 */
export type ApprovalSubmitDecision =
  | "approve_once"
  | "approve_session"
  | "approve_command"
  | "reject";
