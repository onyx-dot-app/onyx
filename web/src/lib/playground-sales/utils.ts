import {
  PLAYGROUND_LIMIT_POLICY,
  PLAYGROUND_RESTRICTED_ERROR_CODE,
} from "@/app/app/types";
import { FetchError, fetchErrorDetail } from "@/lib/fetcher";
import type { SalesAction, SalesHandoff } from "@/lib/playground-sales/types";

/** `sentence` followed by the way to sales, for a surface with no room for a
 * control, such as a tooltip. */
export function withSalesTail(sentence: string, handoff: SalesHandoff): string {
  return handoff.kind === "none" ? sentence : `${sentence} ${handoff.tail}`;
}

/** What a surface with room for a control shows: an admin gets the sentence
 * and the control that opens the panel, a member the sentence with the way to
 * their admin. */
export function salesHandoffParts(
  sentence: string,
  handoff: SalesHandoff
): { text: string; action: SalesAction | null } {
  if (handoff.kind === "panel")
    return { text: sentence, action: handoff.action };
  return { text: withSalesTail(sentence, handoff), action: null };
}

/** The server's sentence when a request was refused by a playground limit or
 * by a feature the playground does not offer; `null` for any other error. */
export function playgroundRefusalDetail(error: unknown): string | null {
  if (!(error instanceof FetchError)) return null;
  const refused =
    error.info?.policy === PLAYGROUND_LIMIT_POLICY ||
    error.info?.error_code === PLAYGROUND_RESTRICTED_ERROR_CODE;
  return refused ? fetchErrorDetail(error) : null;
}
