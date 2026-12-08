import LibraryFilePage from "@/views/LibraryFilePage/page";

interface PageProps {
  params: Promise<{ fileId: string }>;
}

export default async function Page({ params }: PageProps) {
  const { fileId } = await params;
  return <LibraryFilePage key={fileId} fileId={fileId} />;
}
