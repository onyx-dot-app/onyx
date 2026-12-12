import { notFound } from "@opal/navigation";
import { isLibraryFileView } from "@/lib/library/views";
import LibraryPage from "@/views/LibraryPage/page";

interface PageProps {
  params: Promise<{ view: string }>;
}

export default async function Page({ params }: PageProps) {
  const { view } = await params;
  if (!isLibraryFileView(view)) notFound();
  return <LibraryPage view={{ kind: "files", view }} />;
}
