"use client";

import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { usePanel } from "@/lib/customize/hooks";
import { customizeTabHref } from "@/lib/customize/paths";
import AddIntegrationForm, {
  parseAddIntegrationStart,
} from "@/sections/integrations/AddIntegrationForm";
import CatalogBrowsePage from "@/sections/integrations/CatalogBrowsePage";
import CatalogSetupPage from "@/sections/integrations/CatalogSetupPage";

/** The `/new` subpage: the apps of the catalog (`?browse=1`), the setup of
 * a catalog entry (`?catalog=`), or the add form, filled from a link, a
 * custom API or an MCP server. */
export default function AddIntegrationPage() {
  const navigation = useNavigation();
  const from = usePanel();
  const searchParams = useSearchParams();
  const catalogKey = searchParams.get("catalog");
  if (searchParams.get("browse") !== null && from === "admin")
    return <CatalogBrowsePage />;
  if (catalogKey !== null)
    return (
      <CatalogSetupPage key={catalogKey} catalogKey={catalogKey} from={from} />
    );
  return (
    <AddIntegrationForm
      key={searchParams.toString()}
      from={from}
      start={parseAddIntegrationStart(searchParams)}
      onClose={() =>
        navigation.go(
          from === "admin"
            ? ADMIN_ROUTES.INTEGRATIONS.path
            : customizeTabHref("integrations")
        )
      }
    />
  );
}
