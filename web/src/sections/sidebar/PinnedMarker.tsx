import { useTranslations } from "next-intl";
import { SvgPinned } from "@opal/icons";

/** The mark at the end of a pinned row in Recents. */
export default function PinnedMarker() {
  const t = useTranslations("sidebar.chatButton");
  return (
    <SvgPinned
      size={16}
      role="img"
      aria-label={t("pinned.label")}
      className="me-0.5 shrink-0 stroke-text-03"
    />
  );
}
