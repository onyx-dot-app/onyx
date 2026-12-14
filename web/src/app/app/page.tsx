import { redirect } from "@opal/navigation";
import { defaultAgentRedirectTarget } from "@/lib/app/utils";
import { preloadChatRequests } from "@/lib/chat/preload";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import SharedChatPage from "@/sections/chat/SharedChatPage";

export interface PageProps {
  searchParams: Promise<{ [key: string]: string }>;
}

/**
 * The chat renders in `AppChrome`, which keeps it mounted across windows. A
 * shared chat (`sharedChatId`) renders here, in its place.
 */
export default async function Page(props: PageProps) {
  const searchParams = await props.searchParams;
  const sharedChatId = searchParams[SEARCH_PARAM_NAMES.SHARED_CHAT_ID];
  if (sharedChatId) return <SharedChatPage chatId={sharedChatId} />;
  const redirectTarget = defaultAgentRedirectTarget(searchParams);
  if (redirectTarget) redirect(redirectTarget);
  await preloadChatRequests(searchParams);
  return null;
}
