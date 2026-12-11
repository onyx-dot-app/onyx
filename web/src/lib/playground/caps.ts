/** One playground cap as it applies to the tenant, with what is used. */
export interface CapUsage {
  used: number;
  limit: number;
}

/** The playground's caps, shown on the admin pages before they are hit.
 * Every field is absent off the playground. */
export interface PlaygroundCaps {
  connectors?: CapUsage | null;
  /** Pages a web connector's sitemap may list. */
  sitemap_pages?: number | null;
  /** Megabytes one file uploaded to a File connector may have. */
  connector_file_mb?: number | null;
  mcp_servers?: CapUsage | null;
  /** OpenAPI and GraphQL integrations. */
  custom_apis?: CapUsage | null;
}

/** Whether a cap is reached: nothing more of that kind can be added. */
export function capReached(cap: CapUsage | null | undefined): boolean {
  return cap != null && cap.used >= cap.limit;
}
