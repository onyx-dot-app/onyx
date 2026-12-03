"use client";

import { useTranslations } from "next-intl";
import { SvgPlug } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { usePanel } from "@/lib/customize/hooks";
import { customizeTabHref } from "@/lib/customize/paths";
import AddIntegrationForm, {
  parseAddIntegrationStart,
} from "@/sections/integrations/AddIntegrationForm";
import { useIntegrationCatalog } from "@/sections/integrations/useIntegrationCatalog";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";

/** The `/new` subpage: the add form, filled from a link, a custom API, a
 * catalog app that is not added yet, or an MCP server. */
export default function AddIntegrationPage() {
  const t = useTranslations("customize.integrationPage");
  const navigation = useNavigation();
  const from = usePanel();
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
        onClose={() =>
          navigation.go(
            from === "admin"
              ? ADMIN_ROUTES.INTEGRATIONS.path
              : customizeTabHref("integrations")
          )
        }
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
