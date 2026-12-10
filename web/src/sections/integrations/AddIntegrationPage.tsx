"use client";

import { useNavigation, useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { usePanel } from "@/lib/customize/hooks";
import { customizeTabHref } from "@/lib/customize/paths";
import AddIntegrationForm, {
  parseAddIntegrationStart,
} from "@/sections/integrations/AddIntegrationForm";
import McpAppSetupPage from "@/sections/integrations/McpAppSetupPage";

/** The `/new` subpage: the setup of an app of the catalog (`?app=`), or
 * the add form, filled from a link, a custom API or an MCP server. */
export default function AddIntegrationPage() {
  const navigation = useNavigation();
  const from = usePanel();
  const searchParams = useSearchParams();
  const appKey = searchParams.get("app");
  if (appKey !== null && from === "admin")
    return <McpAppSetupPage key={appKey} appKey={appKey} />;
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
