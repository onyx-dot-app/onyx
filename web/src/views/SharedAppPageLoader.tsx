"use client";

import useSWR from "swr";
import { Section } from "@opal/layouts";
import type { BackendChatSession } from "@/app/app/types";
import type { Agent } from "@/lib/agents/types";
import { CHAT_COLUMN_WIDTH } from "@/lib/chat/layout";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { useAppPosition } from "@/lib/navigation/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import ChatHistoryLoader from "@/sections/chat/ChatHistoryLoader";
import { useOpenedSharedChats } from "@/lib/chat/sharedChat";
import SharedAppPage from "@/views/SharedAppPage";

// The id comes from the URL's query and goes into a request path: anything
// but a chat id names no chat.
const CHAT_ID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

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

/**
 * The shared chat that the URL names (`/app?sharedChatId=…`). It loads on the
 * client, as the user's own chat does: a link within /app only rewrites the
 * query. A chat opened before shows at once from the cache, then refreshes.
 */
export default function SharedAppPageLoader() {
  const chatId = useAppPosition().sharedChat();
  const gone = useOpenedSharedChats(
    (state) => chatId !== null && state.gone.includes(chatId)
  );
  const restore = useOpenedSharedChats((state) => state.restore);
  const valid = chatId !== null && CHAT_ID_PATTERN.test(chatId);
  const { data, error, isLoading } = useSWR<BackendChatSession>(
    valid ? SWR_KEYS.sharedChatSession(chatId) : null,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      shouldRetryOnError: false,
      // A chat that loads is shared, also one a status read had found gone
      onSuccess: () => chatId !== null && restore(chatId),
    }
  );
  if (chatId === null) return null;
  if (valid && isLoading)
    return (
      <div className="h-full w-full px-2 sm:px-4 pt-6">
        <Section justifyContent="start" gap={0}>
          <ChatHistoryLoader className={CHAT_COLUMN_WIDTH} />
        </Section>
      </div>
    );
  // A chat that is not shared, or not any more, shows the page's not-found
  // state, as a chat that never was: the page does not say which.
  // A status read that found the chat gone settles it: the page does not
  // wait for this read to fail the same way, which a server error would not.
  const notShared =
    gone || (error instanceof FetchError && error.status === 404);
  const chatSession = notShared ? null : (data ?? null);
  return (
    <SharedAppPage
      key={chatId}
      chatSession={chatSession}
      persona={sharedChatAgent(
        chatSession?.persona_name ?? "",
        chatSession?.persona_id ?? 0
      )}
    />
  );
}
