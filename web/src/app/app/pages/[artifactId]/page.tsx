import HostedPage from "@/sections/hosted-pages/HostedPage";

interface PageProps {
  params: Promise<{ artifactId: string }>;
}

/** A hosted page: `/app/pages/<artifact_id>`. */
export default async function Page({ params }: PageProps) {
  const { artifactId } = await params;
  return <HostedPage key={artifactId} artifactId={artifactId} />;
}
