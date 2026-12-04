import { notFound } from "@opal/navigation";
import { parsePositiveId } from "@/lib/integrations/utils";

interface PageProps {
  params: Promise<{ integrationId: string }>;
}

// The page in the layout shows this integration.
export default async function Page({ params }: PageProps) {
  const { integrationId } = await params;
  if (parsePositiveId(integrationId) === null) notFound();
  return null;
}
