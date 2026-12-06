import { notFound } from "@opal/navigation";

interface PageProps {
  params: Promise<{ integrationId: string }>;
}

// The page in the layout shows this integration.
export default async function Page({ params }: PageProps) {
  const { integrationId } = await params;
  const id = Number(integrationId);
  if (!Number.isInteger(id) || id <= 0) notFound();
  return null;
}
