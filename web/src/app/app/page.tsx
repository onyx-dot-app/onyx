import { redirect } from "@opal/navigation";
import { defaultAgentRedirectTarget } from "@/lib/app/utils";
import { preloadChatRequests } from "@/lib/chat/preload";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";

export interface PageProps {
  searchParams: Promise<{ [key: string]: string }>;
}

/**
 * The chat renders in `AppChrome`, which keeps it mounted across windows. A
 * shared chat (`sharedChatId`) renders there too, loaded on the client.
 */
export default async function Page(props: PageProps) {
  const searchParams = await props.searchParams;
  if (searchParams[SEARCH_PARAM_NAMES.SHARED_CHAT_ID]) return null;
  const redirectTarget = defaultAgentRedirectTarget(searchParams);
  if (redirectTarget) redirect(redirectTarget);
  await preloadChatRequests(searchParams);
  return null;
}
