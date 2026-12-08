import { clearDraft, draftKey, writeDraft } from "@/hooks/useDraft";

/** Where the agent editor keeps the unsaved draft of a new agent. */
export const NEW_AGENT_DRAFT_KEY = draftKey("agent-editor", "new");

/** Agent editor form values that another page may fill in before it opens the
 * editor. The editor restores the draft over its empty form, so these names
 * must match its form values (`initialValues` in `AgentEditorPage`). */
export interface NewAgentDraft {
  name: string;
  description: string;
  instructions: string;
  starter_messages: string[];
  icon_name: string;
  enable_knowledge: boolean;
  is_public: boolean;
}

/** Fills the editor's next new agent with `draft`. The old draft goes first,
 * so a write that storage refuses leaves the editor empty, not stale. */
export function seedNewAgentDraft(draft: NewAgentDraft): void {
  clearDraft(NEW_AGENT_DRAFT_KEY);
  writeDraft(NEW_AGENT_DRAFT_KEY, draft);
}

/** Drops an unsaved new agent, so the editor opens empty. */
export function clearNewAgentDraft(): void {
  clearDraft(NEW_AGENT_DRAFT_KEY);
}
