import {
  SEARCH_PARAM_NAMES,
  type SearchParamName,
} from "@/app/app/services/searchParams";
import { clearDraft, draftKey, readDraft, writeDraft } from "@/hooks/useDraft";

/** The session-storage key prefix of handed-off prompts; logout clears it. */
export const PROMPT_HANDOFF_KEY_PREFIX = draftKey("chatPrompt", "");
const HANDOFF_ID_KEY = draftKey("chatPrompt", "current");
let handoffCount = 0;

/** Keeps `message` in this tab's session storage for the next new chat to
 * put in its composer, and gives the query that asks for it. A message in
 * the URL can pass the proxy's request-line limit and reaches access logs
 * and analytics. Each handoff has its own id, so a page that stays mounted
 * sees a new one; the tab keeps only the newest. When the storage refuses
 * the write, the message goes in the URL. */
export function handOffChatPrompt(
  message: string
): Partial<Record<SearchParamName, string>> {
  // Unique in this tab is enough; `crypto.randomUUID` needs a secure origin.
  handoffCount += 1;
  const id = `${Date.now().toString(36)}-${handoffCount.toString(36)}`;
  const previous = readDraft<string>(HANDOFF_ID_KEY);
  if (previous) clearDraft(draftKey("chatPrompt", previous));
  return writeDraft(draftKey("chatPrompt", id), message) &&
    writeDraft(HANDOFF_ID_KEY, id)
    ? { [SEARCH_PARAM_NAMES.PROMPT_HANDOFF]: id }
    : { [SEARCH_PARAM_NAMES.USER_PROMPT]: message };
}

/** The message that `handOffChatPrompt` kept under `id`, or null. */
export function handedOffChatPrompt(
  id: string | null | undefined
): string | null {
  return id ? readDraft<string>(draftKey("chatPrompt", id)) : null;
}
