import { notFound } from "@opal/navigation";
import { parsePositiveId } from "@/lib/integrations/utils";

interface PageProps {
  params: Promise<{ integrationId: string }>;
}

export default async function Page({ params }: PageProps) {
  const { integrationId } = await params;
  if (parsePositiveId(integrationId) === null) notFound();
  return null;
}
