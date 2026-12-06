import { MessageCard } from "@opal/components";
import { markdown } from "@opal/utils";
import { useTranslations } from "next-intl";
import { CONTACT_SALES_URL } from "@/lib/constants";
import { ValidSources } from "@/lib/connectors/types/source";
import { capReached, type PlaygroundCaps } from "@/lib/playground/caps";

export interface PlaygroundCapsNoticeProps {
  caps: PlaygroundCaps;
  /** The source the page adds; caps that apply to that source alone join
   * the notice. */
  source?: ValidSources;
}

/** The playground's data caps, with what is used, on the admin pages where an
 * admin adds things. Renders nothing off the playground, where `caps` is
 * empty. */
export default function PlaygroundCapsNotice({
  caps,
  source,
}: PlaygroundCapsNoticeProps) {
  const t = useTranslations("common.playground.caps");
  const connectors = caps.connectors;
  const reached = capReached(connectors);
  const lines: string[] = [];
  if (connectors) {
    const args = {
      used: connectors.used,
      limit: connectors.limit,
      salesUrl: CONTACT_SALES_URL,
    };
    lines.push(reached ? t("connectorsReached", args) : t("connectors", args));
  }
  if (source === ValidSources.Web && caps.sitemap_pages != null) {
    lines.push(t("sitemapPages", { limit: caps.sitemap_pages }));
  }
  if (source === ValidSources.File && caps.connector_file_mb != null) {
    lines.push(t("connectorFileSize", { limit: caps.connector_file_mb }));
  }
  if (lines.length === 0) return null;
  return (
    <MessageCard
      variant={reached ? "warning" : "info"}
      title={t("title")}
      description={markdown(lines.join("\n\n"))}
    />
  );
}
