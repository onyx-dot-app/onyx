import {
  HOST_PAGE_TOOL_NAME,
  PUBLISH_PAGE_VERSION_TOOL_NAME,
} from "@/lib/hostedPages/stream";

// The tools whose call can publish a page's data requests.
const PAGE_REQUEST_TOOL_NAMES: readonly string[] = [
  HOST_PAGE_TOOL_NAME,
  PUBLISH_PAGE_VERSION_TOOL_NAME,
];

/** One data request of the list, as the server resolved it. */
export interface PageRequestApprovalItem {
  /** The name that the page asks for the request by. */
  name: string;
  /** The integration's name. */
  app: string;
  /** The action's display name. */
  action: string;
  /** The arguments that each run of the request sends. */
  arguments: Record<string, unknown>;
}

/** The approval arguments of a publish of a hosted page's data requests
 * (backend `integrations/page_requests.py:PageRequestsApproval`): the whole
 * list as the server resolved it, not the model's own arguments. */
export interface PageRequestsApproval {
  kind: "hosted_page_requests";
  page: string;
  requests: PageRequestApprovalItem[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isItem(value: unknown): value is PageRequestApprovalItem {
  return (
    isRecord(value) &&
    typeof value.name === "string" &&
    typeof value.app === "string" &&
    typeof value.action === "string" &&
    isRecord(value.arguments)
  );
}

/** Whether an approval request is the publish card of a hosted page's data
 * requests. The tool name identifies it, because the arguments of an
 * integration tool can have any shape. */
export function isPageRequestsApproval(
  toolName: string,
  value: unknown
): value is PageRequestsApproval {
  return (
    PAGE_REQUEST_TOOL_NAMES.includes(toolName) &&
    isRecord(value) &&
    value.kind === "hosted_page_requests" &&
    typeof value.page === "string" &&
    Array.isArray(value.requests) &&
    value.requests.every(isItem)
  );
}
