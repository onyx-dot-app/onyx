import { fetchSS } from "@/lib/utilsSS";
import type { Agent } from "@/lib/agents/types";
import type { BackendChatSession } from "@/app/app/types";
import SharedChatDisplay from "@/sections/chat/SharedChatDisplay";

/** The agent of a shared chat, of which the reader gets only a name. */
function sharedChatAgent(name: string, id: number): Agent {
  return {
    id,
    name,
    is_listed: true,
    is_public: true,
    display_priority: 0,
    description: "",
    document_sets: [],
    tools: [],
    owner: null,
    owner_group: null,
    user_permission: null,
    starter_messages: null,
    builtin_persona: false,
    is_featured: false,
    users: [],
    groups: [],
    user_file_ids: [],
    system_prompt: null,
    task_prompt: null,
    datetime_aware: true,
    replace_base_system_prompt: false,
  };
}

const CHAT_ID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

async function getSharedChat(
  chatId: string
): Promise<BackendChatSession | null> {
  // The id comes from the URL's query and goes into a backend path: anything
  // but a chat id names no chat.
  if (!CHAT_ID_PATTERN.test(chatId)) return null;
  const response = await fetchSS(
    `/chat/get-chat-session/${encodeURIComponent(chatId)}?is_shared=True`
  );
  if (!response.ok) return null;
  const chatSession: BackendChatSession = await response.json();
  return chatSession;
}

interface SharedChatPageProps {
  chatId: string;
}

/**
 * A shared chat, read-only (`/app?sharedChatId=…`). The server loads it, so
 * the first paint has its messages. `/app`'s layout has checked the session.
 */
export default async function SharedChatPage({ chatId }: SharedChatPageProps) {
  // An unreachable backend renders the not-found state, not a crash
  const chatSession = await getSharedChat(chatId).catch(() => null);
  return (
    <SharedChatDisplay
      chatSession={chatSession}
      persona={sharedChatAgent(
        chatSession?.persona_name ?? "",
        chatSession?.persona_id ?? 0
      )}
    />
  );
}
