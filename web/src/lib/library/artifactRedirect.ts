import type { NextRequest } from "next/server";
import {
  type ArtifactLink,
  artifactLinkDestination,
  parseArtifactLink,
} from "@/lib/chat/artifactLink";
import type { ChatArtifactFile } from "@/lib/chat/publishedFiles";
import { fetchSS } from "@/lib/utilsSS";

const ARTIFACT_LINK_PREFIX = "/app/artifacts/";

/** The metadata of the link's version, or null when the read fails. */
async function readArtifact(
  request: NextRequest,
  { artifactId, version }: ArtifactLink
): Promise<ChatArtifactFile | null> {
  const query = version === null ? "" : `?version=${version}`;
  try {
    const response = await fetchSS(
      `/chat/artifacts/${artifactId}${query}`,
      undefined,
      request.cookies
    );
    return response.ok ? await response.json() : null;
  } catch {
    return null;
  }
}

/**
 * Where an artifact link (`/app/artifacts/<id>[/v<N>]`) goes: the Library file
 * page, the owning chat or its shared view; else null. The request proxy
 * redirects to it with a real HTTP redirect. Other links stay on the link
 * page, which shows the file alone or the unavailable page.
 */
export async function artifactLinkHref(
  request: NextRequest
): Promise<string | null> {
  const { pathname } = request.nextUrl;
  if (!pathname.startsWith(ARTIFACT_LINK_PREFIX)) return null;
  const link = parseArtifactLink(pathname);
  if (!link) return null;
  const destination = artifactLinkDestination(
    await readArtifact(request, link),
    link
  );
  return "href" in destination ? destination.href : null;
}
