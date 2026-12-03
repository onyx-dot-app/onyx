import { MessageCard } from "@opal/components";
import { markdown } from "@opal/utils";
import { useTranslations } from "next-intl";
import { CONTACT_SALES_URL } from "@/lib/constants";
import { capReached, type PlaygroundCaps } from "@/lib/playground/caps";

export interface PlaygroundCapsNoticeProps {
  caps: PlaygroundCaps;
}

/** The playground's data caps, with what is used, on the admin pages where an
 * admin adds things. Renders nothing off the playground, where `caps` is
 * empty. */
export default function PlaygroundCapsNotice({
  caps,
}: PlaygroundCapsNoticeProps) {
  const t = useTranslations("common.playground.caps");
  const connectors = caps.connectors;
  if (!connectors) return null;
  const args = {
    used: connectors.used,
    limit: connectors.limit,
    salesUrl: CONTACT_SALES_URL,
  };
  const reached = capReached(connectors);
  return (
    <MessageCard
      variant={reached ? "warning" : "info"}
      title={t("title")}
      description={markdown(
        reached ? t("connectorsReached", args) : t("connectors", args)
      )}
    />
  );
}
