// Only modules that run on the server too: the request proxy (src/proxy.ts)
// uses this module.
import type { Route } from "next";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import type { ChatArtifactFile } from "@/lib/chat/publishedFiles";
import { libraryFileHref, libraryOpensVersion } from "@/lib/library/paths";
import { routeWithQuery } from "@/lib/routes";
import { UUID_SOURCE } from "@/lib/uuid";

/** An artifact link's artifact and version (null: the newest). */
export interface ArtifactLink {
  artifactId: string;
  version: number | null;
}

// The path of an artifact link, `/app/artifacts/<artifact_id>[/v<N>]`, which
// the artifact tools give the model (backend `artifact_url`).
const ARTIFACT_LINK_PATH = new RegExp(
  `^/app/artifacts/(${UUID_SOURCE})(?:/v(\\d+))?/?$`,
  "i"
);

/** A VM file that an answer links: the chat and the path as the link gives it. */
export interface VmLink {
  chatSessionId: string;
  path: string;
}

// A chat's workspace in its VM (backend `session_workspace`).
const WORKSPACE_PATH = new RegExp(
  `^/home/onyx/workspaces/(${UUID_SOURCE})/`,
  "i"
);

/**
 * The VM file that `href` links to: a path in a chat's workspace, or a
 * relative path or file name (`isRelativeFile`), such as `outputs/report.pdf`
 * or `counts.csv`, in the chat `chatSessionId`.
 * Null for any other link. Such a file is scratch: the chat keeps no copy.
 */
export function parseVmLink(
  href: string,
  chatSessionId: string | null,
  isRelativeFile: boolean
): VmLink | null {
  const workspace = WORKSPACE_PATH.exec(href);
  if (workspace?.[1]) return { chatSessionId: workspace[1], path: href };
  if (isRelativeFile && chatSessionId) return { chatSessionId, path: href };
  return null;
}

/** Where the browser opens a VM link: the file as it is now in the VM. */
export function vmFileUrl(link: VmLink): string {
  return `/api/chat/sessions/${encodeURIComponent(
    link.chatSessionId
  )}/vm-file?path=${encodeURIComponent(link.path)}`;
}

/**
 * The artifact that `href` links to, on any origin, or null for any other
 * link. The backend's WEB_DOMAIN can differ from the page's origin, and the
 * metadata request checks access either way.
 */
export function parseArtifactLink(href: string): ArtifactLink | null {
  let pathname: string;
  try {
    pathname = new URL(href, "http://localhost").pathname;
  } catch {
    return null;
  }
  const match = ARTIFACT_LINK_PATH.exec(pathname);
  if (!match?.[1]) return null;
  return {
    artifactId: match[1],
    version: match[2] === undefined ? null : Number(match[2]),
  };
}

/**
 * Where an artifact link goes. `library`: the Library file page, for a file
 * in the viewer's Library. `chat`: the owning chat, and `shared`: its shared
 * view, each with the version in the panel (`useOpenArtifactFromUrl`).
 * `fileOnly`: the link page shows the version alone. `unavailable`: the
 * read failed (`file` is null).
 */
export type ArtifactLinkDestination =
  | { kind: "library"; href: ReturnType<typeof libraryFileHref> }
  | { kind: "chat" | "shared"; href: Route }
  | { kind: "fileOnly" | "unavailable" };

export function artifactLinkDestination(
  file: ChatArtifactFile | null,
  { artifactId, version }: ArtifactLink
): ArtifactLinkDestination {
  if (file === null) return { kind: "unavailable" };
  if (file.library !== null && libraryOpensVersion(version))
    return { kind: "library", href: libraryFileHref(artifactId, version) };
  if (file.access === "file_only") return { kind: "fileOnly" };
  const artifact = {
    [SEARCH_PARAM_NAMES.ARTIFACT_ID]: artifactId,
    [SEARCH_PARAM_NAMES.ARTIFACT_VERSION]: version ?? undefined,
  };
  return file.access === "owner"
    ? {
        kind: "chat",
        href: routeWithQuery("/app", {
          [SEARCH_PARAM_NAMES.CHAT_ID]: file.chat_id,
          ...artifact,
        }),
      }
    : {
        kind: "shared",
        href: routeWithQuery("/app", {
          [SEARCH_PARAM_NAMES.SHARED_CHAT_ID]: file.chat_id,
          ...artifact,
        }),
      };
}
