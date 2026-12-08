import LibraryPage from "@/views/LibraryPage/page";

interface PageProps {
  params: Promise<{ folderId: string }>;
}

export default async function Page({ params }: PageProps) {
  const { folderId } = await params;
  return <LibraryPage view={{ kind: "folder", folderId }} />;
}
