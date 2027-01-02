import {
  isFailedCustomToolDelta,
  PacketType,
  type Packet,
} from "@/app/app/services/streamingModels";

export const HOST_PAGE_TOOL_NAME = "host_page";
export const PUBLISH_PAGE_VERSION_TOOL_NAME = "publish_page_version";

export interface HostedPageResult {
  artifactId: string;
  name: string;
  title: string | null;
}

/** The page that a result packet of the agent's `host_page` call says it
 *  hosted. Null for any other packet and for a call that failed. */
export function hostedPageResult(obj: Packet["obj"]): HostedPageResult | null {
  if (
    obj.type !== PacketType.CUSTOM_TOOL_DELTA ||
    obj.tool_name !== HOST_PAGE_TOOL_NAME ||
    isFailedCustomToolDelta(obj)
  ) {
    return null;
  }
  const artifactId: unknown = obj.data?.library_file_id;
  const name: unknown = obj.data?.name;
  const title: unknown = obj.data?.title;
  if (typeof artifactId !== "string" || typeof name !== "string") return null;
  return { artifactId, name, title: typeof title === "string" ? title : null };
}
