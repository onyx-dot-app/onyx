"use client";

import { useTranslations } from "next-intl";
import { SvgPlug } from "@opal/icons";
import { useSearchParams } from "@opal/navigation";
import AddIntegrationForm, {
  parseAddIntegrationStart,
} from "@/sections/integrations/AddIntegrationForm";
import { useIntegrationCatalog } from "@/sections/integrations/useIntegrationCatalog";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";

interface AddIntegrationPageProps {
  from: "admin" | "customize";
  onClose: () => void;
}

/** The `/new` subpage: the add form, filled from a link, a custom API, a
 * catalog app that is not added yet, or an MCP server. */
export default function AddIntegrationPage({
  from,
  onClose,
}: AddIntegrationPageProps) {
  const t = useTranslations("customize.integrationPage");
  const searchParams = useSearchParams();
  const listCrumb = useListCrumb("integrations");
  const catalog = useIntegrationCatalog(true);
  const start = parseAddIntegrationStart(
    searchParams,
    (id) => catalog.items.find((item) => item.id === id)?.preset
  );
  if (start)
    return (
      <AddIntegrationForm
        key={searchParams.toString()}
        from={from}
        start={start}
        onClose={onClose}
        page={{ trail: [listCrumb], icon: SvgPlug }}
      />
    );
  // A link to a catalog app that is added or gone.
  return (
    <CustomizePanel
      trail={[listCrumb]}
      icon={SvgPlug}
      title={t("title")}
      loading={catalog.loading}
      error={t("loadFailed")}
    />
  );
}
