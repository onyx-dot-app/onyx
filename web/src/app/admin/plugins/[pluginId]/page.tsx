import { notFound } from "@opal/navigation";
import { isPluginId } from "@/lib/customize/paths";

interface PageProps {
  params: Promise<{ pluginId: string }>;
}

export default async function Page({ params }: PageProps) {
  const { pluginId } = await params;
  if (!isPluginId(pluginId)) notFound();
  return null;
}
