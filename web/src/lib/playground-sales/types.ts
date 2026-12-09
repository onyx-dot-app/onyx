import type { IconFunctionComponent } from "@opal/types";

/** Where an admin opened the Talk to sales panel; sales reads it in the lead
 * email as "Opened from". */
export const SALES_SOURCES = [
  "corner",
  "deep-link",
  "caps-notice",
  "restricted-feature",
  "chat-limit",
  "refusal-toast",
] as const;
export type SalesSource = (typeof SALES_SOURCES)[number];

export function isSalesSource(value: string): value is SalesSource {
  return (SALES_SOURCES as readonly string[]).includes(value);
}

/** The query parameter that opens the panel, for links from emails. */
export const SALES_PANEL_PARAM = "talk-to-sales";

export type SalesLeadKind = "call" | "email";

/** A control that opens the panel: a button, a card action, a toast action
 * (`ToastAction` has the same shape). */
export interface SalesAction {
  icon: IconFunctionComponent;
  label: string;
  onClick: () => void;
}

/** How the current user reaches sales:
 * - `panel`: a playground admin, with a choice set up, opens the Talk to sales
 *   panel through `action`;
 * - `askAdmin`: a playground member asks their admin;
 * - `none`: off the playground, or nothing is set up.
 * `tail` is the sentence a surface appends to its own. */
export type SalesHandoff =
  | { kind: "panel"; tail: string; action: SalesAction }
  | { kind: "askAdmin"; tail: string }
  | { kind: "none" };
