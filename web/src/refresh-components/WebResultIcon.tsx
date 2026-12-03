"use client";

import { ValidSources } from "@/lib/connectors/types/source";
import { getSourceMetadata } from "@/lib/connectors/utils";
import type { OnyxDocument } from "@/lib/search/types";
import type { IconFunctionComponent, IconProps } from "@opal/types";
import { SvgOnyxLogo, SvgGitHub } from "@opal/logos";
import { faviconIcon } from "@/lib/timeline/components/bodies/favicon";

function hostnameOf(url: string): string | null {
  return URL.canParse(url) ? new URL(url).hostname || null : null;
}

/**
 * A web page's icon: the Onyx or GitHub logo for their sites, else the
 * site's favicon, which `faviconIcon` never looks up for a private host.
 */
export function WebResultIcon({
  url,
  size = 18,
}: {
  url: string;
  size?: number;
}) {
  const hostname = hostnameOf(url);
  if (hostname?.includes("onyx.app"))
    return <SvgOnyxLogo size={size} className="dark:text-white text-black" />;
  if (hostname === "github.com" || hostname?.endsWith(".github.com"))
    return <SvgGitHub size={size} />;
  const Favicon = faviconIcon(url);
  return <Favicon size={size} />;
}

/** A web result, as opposed to a document from a connector. */
export function isWebResult(document: OnyxDocument): boolean {
  return document.is_internet || document.source_type === ValidSources.Web;
}

// One icon component per site, so a row's icon keeps its identity
const siteIcons = new Map<string, IconFunctionComponent>();

/** A document's source icon: the site's icon for a web result. */
export function documentIcon(document: OnyxDocument): IconFunctionComponent {
  if (!isWebResult(document))
    return getSourceMetadata(document.source_type).icon;
  const hostname = hostnameOf(document.link) ?? "";
  let icon = siteIcons.get(hostname);
  if (!icon) {
    const url = hostname && `https://${hostname}`;
    icon = ({ size }: IconProps) => <WebResultIcon url={url} size={size} />;
    siteIcons.set(hostname, icon);
  }
  return icon;
}
