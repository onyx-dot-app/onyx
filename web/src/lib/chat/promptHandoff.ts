import { clearDraft, draftKey, readDraft, writeDraft } from "@/hooks/useDraft";

/** The session-storage key prefix of handed-off prompts; logout clears it. */
export const PROMPT_HANDOFF_KEY_PREFIX = draftKey("chatPrompt", "");
const HANDOFF_KEY = draftKey("chatPrompt", "handoff");
let handoffCount = 0;

interface Handoff {
  id: string;
  message: string;
}

/** Keeps `message` in this tab's session storage for the next new chat to
 * put in its composer, and gives the id that asks for it, or null when the
 * storage refuses the write. The message never goes in the URL: it can pass
 * the proxy's request-line limit and reaches access logs and analytics. One
 * key holds the id with the message, so one write either keeps both or
 * fails; the tab keeps only the newest handoff, and each has its own id, so
 * a page that stays mounted sees a new one. */
export function handOffChatPrompt(message: string): string | null {
  // Unique in this tab is enough; `crypto.randomUUID` needs a secure origin.
  handoffCount += 1;
  const id = `${Date.now().toString(36)}-${handoffCount.toString(36)}`;
  if (writeDraft<Handoff>(HANDOFF_KEY, { id, message })) return id;
  clearDraft(HANDOFF_KEY);
  return null;
}

/** The message that `handOffChatPrompt` kept under `id`, or null. */
export function handedOffChatPrompt(
  id: string | null | undefined
): string | null {
  if (!id) return null;
  const handoff = readDraft<Handoff>(HANDOFF_KEY);
  return handoff?.id === id ? handoff.message : null;
}
