"use client";

import { ValidSources } from "@/lib/connectors/types/source";
import { getSourceMetadata } from "@/lib/connectors/utils";
import type { OnyxDocument } from "@/lib/search/types";
import type { IconFunctionComponent, IconProps } from "@opal/types";
import { useState } from "react";
import { SvgOnyxLogo, SvgGitHub } from "@opal/logos";

function hostnameOf(url: string): string {
  return URL.canParse(url) ? new URL(url).hostname : "onyx.app";
}

export function WebResultIcon({
  url,
  size = 18,
}: {
  url: string;
  size?: number;
}) {
  const [error, setError] = useState(false);
  const hostname = hostnameOf(url);
  const WebIcon = getSourceMetadata(ValidSources.Web).icon;
  return (
    <>
      {hostname.includes("onyx.app") ? (
        <SvgOnyxLogo size={size} className="dark:text-white text-black" />
      ) : hostname === "github.com" || hostname.endsWith(".github.com") ? (
        <SvgGitHub size={size} />
      ) : !error ? (
        <img
          className="my-0 rounded-full py-0"
          src={`https://t3.gstatic.com/faviconV2?client=SOCIAL&type=FAVICON&fallback_opts=TYPE,SIZE,URL&url=https://${hostname}&size=128`}
          alt="favicon"
          height={size}
          onError={() => setError(true)}
          width={size}
          style={{
            height: `${size}px`,
            width: `${size}px`,
            background: "transparent",
          }}
        />
      ) : (
        <WebIcon size={size} className="text-text-04 shrink-0" />
      )}
    </>
  );
}

/** A web result, as opposed to a document from a connector. */
export function isWebResult(document: OnyxDocument): boolean {
  return document.is_internet || document.source_type === ValidSources.Web;
}

// One icon component per site, so a row's icon keeps its identity and its
// favicon's load state
const siteIcons = new Map<string, IconFunctionComponent>();

/** A document's source icon: the site's favicon for a web result. */
export function documentIcon(document: OnyxDocument): IconFunctionComponent {
  if (!isWebResult(document))
    return getSourceMetadata(document.source_type).icon;
  const hostname = hostnameOf(document.link);
  let icon = siteIcons.get(hostname);
  if (!icon) {
    const url = `https://${hostname}`;
    icon = ({ size }: IconProps) => <WebResultIcon url={url} size={size} />;
    siteIcons.set(hostname, icon);
  }
  return icon;
}
