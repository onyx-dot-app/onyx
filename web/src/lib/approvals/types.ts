/**
 * A user's decision on an approval request in chat.
 * "approve_command": only for an app request of a chat's VM command.
 * "approve_always": only for a sandbox browser site; it adds the site to the
 * user's allowed sites, or to the automation's in an automation run's chat.
 */
export type ApprovalSubmitDecision =
  | "approve_once"
  | "approve_session"
  | "approve_command"
  | "approve_always"
  | "reject";
