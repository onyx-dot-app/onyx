import { notFound, redirect } from "@opal/navigation";
import { agentPageTabHref } from "@/lib/customize/paths";

interface PageProps {
  params: Promise<{ id: string }>;
}

// Agent stats moved to the Activity tab of the agent's page. Old links and
// bookmarks still open them.
export default async function Page({ params }: PageProps) {
  const { id } = await params;
  if (!/^\d+$/.test(id)) notFound();
  redirect(agentPageTabHref(Number(id), "customize", "activity"));
}
