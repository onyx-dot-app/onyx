import { parseErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  CardPath,
  SpendingLimitCard,
  SpendingLimitCardUpdate,
  SpendingLimitRequest,
  SpendingLimitUpdate,
} from "@/lib/spendingLimits/types";

/** Sends one write and returns the card it changed. */
async function send(
  route: string,
  method: "POST" | "PATCH" | "DELETE",
  body?: SpendingLimitRequest | SpendingLimitUpdate | SpendingLimitCardUpdate
): Promise<SpendingLimitCard> {
  const response = await fetch(`${SWR_KEYS.spendingLimits}/${route}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response, response.statusText));
  }
  return response.json();
}

export const createSpendingLimit = (
  path: CardPath,
  limit: SpendingLimitRequest
) => send(`${path}/limits`, "POST", limit);

/** Changes one limit. The expected period and models are the ones the editor
 *  opened with: the server refuses the change if another one moved them. */
export const updateSpendingLimit = (
  limitId: number,
  limit: SpendingLimitUpdate
) => send(`limits/${limitId}`, "PATCH", limit);

export const deleteSpendingLimit = (limitId: number) =>
  send(`limits/${limitId}`, "DELETE");

/** Turns every limit on one card on or off. The limits stay. */
export const setSpendingLimitCardEnabled = (path: CardPath, enabled: boolean) =>
  send(path, "PATCH", { enabled });

/** Counts one limit's usage from now until its next reset. */
export const resetSpendingLimitUsage = (limitId: number) =>
  send(`limits/${limitId}/reset-usage`, "POST");
