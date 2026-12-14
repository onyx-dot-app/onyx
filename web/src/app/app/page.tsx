import { redirect } from "@opal/navigation";
import { defaultAgentRedirectTarget } from "@/lib/app/utils";
import { preloadChatRequests } from "@/lib/chat/preload";

export interface PageProps {
  searchParams: Promise<{ [key: string]: string }>;
}

/** The chat renders in `AppChrome`, which keeps it mounted across windows. */
export default async function Page(props: PageProps) {
  const searchParams = await props.searchParams;
  const redirectTarget = defaultAgentRedirectTarget(searchParams);
  if (redirectTarget) redirect(redirectTarget);
  await preloadChatRequests(searchParams);
  return null;
}
