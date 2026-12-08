import { redirect } from "@opal/navigation";
import { libraryFileHref } from "@/lib/library/paths";

interface PageProps {
  params: Promise<{ fileId: string }>;
  searchParams: Promise<{ version?: string }>;
}

/** An older link to a Library file: the file opens in a new chat's panel. */
export default async function Page({ params, searchParams }: PageProps) {
  const { fileId } = await params;
  const version = Number((await searchParams).version);
  redirect(libraryFileHref(fileId, Number.isInteger(version) ? version : null));
}
