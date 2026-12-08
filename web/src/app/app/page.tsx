import { redirect } from "@opal/navigation";
import AppPage from "@/views/AppPage";
import { defaultAgentRedirectTarget } from "@/lib/app/utils";

export interface PageProps {
  searchParams: Promise<{ [key: string]: string }>;
}

export default async function Page(props: PageProps) {
  const searchParams = await props.searchParams;

  const redirectTarget = defaultAgentRedirectTarget(searchParams);
  if (redirectTarget) redirect(redirectTarget);

  const firstMessage = searchParams.firstMessage;

  return <AppPage firstMessage={firstMessage} />;
}
