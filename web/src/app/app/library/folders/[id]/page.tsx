import LibraryFolderPage from "@/sections/library/LibraryFolderPage";

export default async function Page({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <LibraryFolderPage key={id} folderId={id} />;
}
