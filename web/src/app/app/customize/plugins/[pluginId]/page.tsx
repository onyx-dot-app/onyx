import { notFound } from "@opal/navigation";
import { isPluginId } from "@/lib/customize/paths";

interface PageProps {
  params: Promise<{ pluginId: string }>;
}

// The page in the layout shows this plugin.
export default async function Page({ params }: PageProps) {
  const { pluginId } = await params;
  if (!isPluginId(pluginId)) notFound();
  return null;
}
