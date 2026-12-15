import type { IconProps } from "@opal/types";
import {
  SvgBarChart,
  SvgGlobe,
  SvgImage,
  SvgLink,
  SvgSearch,
} from "@opal/icons";

export const OPEN_URL_TOOL_NAME = "open_url";

export const SEARCH_TOOL_ID = "SearchTool";
export const IMAGE_GENERATION_TOOL_ID = "ImageGenerationTool";
export const WEB_SEARCH_TOOL_ID = "WebSearchTool";
export const OPEN_URL_TOOL_ID = "OpenURLTool";
export const FILE_READER_TOOL_ID = "FileReaderTool";
export const KNOWLEDGE_GRAPH_TOOL_ID = "KnowledgeGraphTool";
export const MEMORY_TOOL_ID = "MemoryTool";
export const SHOW_WIDGET_TOOL_ID = "ShowWidgetTool";

export const SYSTEM_TOOL_ICONS: Record<
  string,
  React.FunctionComponent<IconProps>
> = {
  [SEARCH_TOOL_ID]: SvgSearch,
  [WEB_SEARCH_TOOL_ID]: SvgGlobe,
  [IMAGE_GENERATION_TOOL_ID]: SvgImage,
  [OPEN_URL_TOOL_ID]: SvgLink,
  [SHOW_WIDGET_TOOL_ID]: SvgBarChart,
};

import { ADMIN_ROUTES } from "@/lib/admin-routes";

/**
 * Where an admin goes to configure a built-in tool.
 */
export const ADMIN_CONFIG_LINKS: Record<
  string,
  { href: string; tooltip: string }
> = {
  [IMAGE_GENERATION_TOOL_ID]: {
    href: ADMIN_ROUTES.LLM_MODELS.path,
    tooltip: "Configure Image Generation",
  },
  [WEB_SEARCH_TOOL_ID]: {
    href: ADMIN_ROUTES.WEB_SEARCH.path,
    tooltip: "Configure Web Search",
  },
};

/** Where an admin goes for a tool that is neither built-in nor from MCP. */
export const OPENAPI_ADMIN_CONFIG = {
  href: ADMIN_ROUTES.INTEGRATIONS.path,
  tooltip: "Manage integrations",
};
