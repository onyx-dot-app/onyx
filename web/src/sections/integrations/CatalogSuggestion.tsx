"use client";

import { useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import { useNavigation } from "@opal/navigation";
import { usePanel } from "@/lib/customize/hooks";
import { setUpCatalogEntryHref } from "@/lib/customize/paths";
import { useIntegrationCatalog } from "@/lib/integrations/hooks";
import type { CatalogIntegrationView } from "@/lib/integrations/types";
import { canSetUpCatalogEntry } from "@/lib/integrations/utils";
import { catalogLogo } from "@/sections/integrations/integrationLogo";

/** The origin, path and query of a URL, without a trailing slash on the
 * path or a fragment. The query names the server too. Null when the value
 * is not a URL. */
function serverKey(value: string): string | null {
  try {
    const url = new URL(value.trim());
    return `${url.origin}${url.pathname.replace(/\/+$/, "")}${url.search}`;
  } catch {
    return null;
  }
}

function catalogEntryForServer(
  entries: CatalogIntegrationView[],
  serverUrl: string
): CatalogIntegrationView | undefined {
  const key = serverKey(serverUrl);
  if (key === null) return undefined;
  return entries.find((entry) =>
    entry.products.some((product) => serverKey(product.url) === key)
  );
}

interface CatalogSuggestionProps {
  serverUrl: string;
}

/** Points to the catalog setup of a server that the catalog knows. That
 * page has the vendor steps, the redirect URI and the right sign-in. */
export default function CatalogSuggestion({
  serverUrl,
}: CatalogSuggestionProps) {
  const t = useTranslations("admin.integrations");
  const navigation = useNavigation();
  const panel = usePanel();
  const { data } = useIntegrationCatalog();
  const entry = catalogEntryForServer(data ?? [], serverUrl);
  if (!entry || !canSetUpCatalogEntry(entry, panel)) return null;

  return (
    <MessageCard
      variant="info"
      icon={catalogLogo(entry)}
      title={t("add.useCatalogTitle", { name: entry.name })}
      description={t("add.useCatalogDescription")}
      outerPadding={1}
      innerPadding={1}
      rightChildren={
        <Button
          prominence="secondary"
          onClick={() => navigation.go(setUpCatalogEntryHref(entry.key, panel))}
        >
          {t("catalog.setUpLabel", { name: entry.name })}
        </Button>
      }
    />
  );
}
