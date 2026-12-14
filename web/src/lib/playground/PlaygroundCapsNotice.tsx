import { MessageCard } from "@opal/components";
import { markdown } from "@opal/utils";
import { useTranslations } from "next-intl";
import { ValidSources } from "@/lib/connectors/types/source";
import { capReached, type PlaygroundCaps } from "@/lib/playground/caps";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import { salesHandoffParts } from "@/lib/playground-sales/utils";
import SalesActionButton from "@/sections/playground-sales/SalesActionButton";

export interface PlaygroundCapsNoticeProps {
  caps: PlaygroundCaps;
  /** The page's kind: connector pages show the connector caps, the
   * Integrations page the MCP server and custom API caps. */
  kind?: "connectors" | "integrations";
  /** The source the page adds; caps that apply to that source alone join
   * the notice. */
  source?: ValidSources;
}

/** The playground's data caps, with what is used, on the admin pages where an
 * admin adds things, and the way to sales. Renders nothing off the
 * playground, where `caps` is empty. */
export default function PlaygroundCapsNotice({
  caps,
  kind = "connectors",
  source,
}: PlaygroundCapsNoticeProps) {
  const t = useTranslations("common.playground.caps");
  const handoff = useSalesHandoff("caps-notice");
  const connectors = kind === "connectors" ? caps.connectors : null;
  const integrations =
    kind === "integrations"
      ? ([
          { cap: caps.mcp_servers, line: "mcpServers" },
          { cap: caps.custom_apis, line: "customApis" },
        ] as const)
      : [];
  const reached =
    capReached(connectors) || integrations.some(({ cap }) => capReached(cap));
  const lines: string[] = [];
  if (connectors) {
    const args = { used: connectors.used, limit: connectors.limit };
    lines.push(reached ? t("connectorsReached", args) : t("connectors", args));
  }
  if (
    kind === "connectors" &&
    source === ValidSources.Web &&
    caps.sitemap_pages != null
  ) {
    lines.push(t("sitemapPages", { limit: caps.sitemap_pages }));
  }
  if (
    kind === "connectors" &&
    source === ValidSources.File &&
    caps.connector_file_mb != null
  ) {
    lines.push(t("connectorFileSize", { limit: caps.connector_file_mb }));
  }
  const integrationLines = integrations.flatMap(({ cap, line }) =>
    cap ? [t(line, { used: cap.used, limit: cap.limit })] : []
  );
  if (integrationLines.length > 0) {
    lines.push(...integrationLines, t("integrationsFooter"));
  }
  if (lines.length === 0) return null;
  const { text, action } = salesHandoffParts(lines.join("\n\n"), handoff);
  return (
    <MessageCard
      variant={reached ? "warning" : "info"}
      title={t("title")}
      description={markdown(text)}
      rightChildren={action && <SalesActionButton action={action} size="sm" />}
    />
  );
}
