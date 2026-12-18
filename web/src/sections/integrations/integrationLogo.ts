import {
  SvgAirtable,
  SvgAsana,
  SvgAWS,
  SvgAzure,
  SvgBitbucket,
  SvgBox,
  SvgCalculatorLib,
  SvgClickUp,
  SvgCloudflare,
  SvgCoda,
  SvgConfluence,
  SvgDatabricks,
  SvgDiscord,
  SvgDropbox,
  SvgFigma,
  SvgFireflies,
  SvgFreshdesk,
  SvgGitBook,
  SvgGitHub,
  SvgGitLab,
  SvgGmail,
  SvgGong,
  SvgGoogle,
  SvgGoogleCalendar,
  SvgGoogleDocs,
  SvgGoogleDrive,
  SvgGoogleSheets,
  SvgGoogleSlides,
  SvgGoogleTasks,
  SvgHubSpot,
  SvgJira,
  SvgLinear,
  SvgMicrosoft,
  SvgNotion,
  SvgOneDrive,
  SvgOutlook,
  SvgProductboard,
  SvgSalesforce,
  SvgSentry,
  SvgSharePoint,
  SvgSlack,
  SvgSnowflake,
  SvgTeams,
  SvgVercel,
  SvgZendesk,
  SvgZoom,
} from "@opal/logos";
import { tintedIcon } from "@opal/components";
import type { IconFunctionComponent } from "@opal/types";
import type {
  IntegrationShape,
  CatalogIntegrationView,
  CatalogEntryProduct,
} from "@/lib/integrations/types";
import { stableTint } from "@/sections/customize/skillIcon";
import { INTEGRATION_SHAPE_ICONS } from "@/sections/integrations/integrationLabels";

interface Brand {
  icon: IconFunctionComponent;
  hosts: readonly string[];
  names: readonly string[];
}

const BRANDS: readonly Brand[] = [
  {
    icon: SvgGitHub,
    hosts: ["github.com", "githubcopilot.com"],
    names: ["github"],
  },
  { icon: SvgGitLab, hosts: ["gitlab.com"], names: ["gitlab"] },
  { icon: SvgBitbucket, hosts: ["bitbucket.org"], names: ["bitbucket"] },
  { icon: SvgSlack, hosts: ["slack.com"], names: ["slack"] },
  { icon: SvgLinear, hosts: ["linear.app"], names: ["linear"] },
  { icon: SvgNotion, hosts: ["notion.com", "notion.so"], names: ["notion"] },
  { icon: SvgSentry, hosts: ["sentry.dev", "sentry.io"], names: ["sentry"] },
  {
    icon: SvgJira,
    hosts: ["atlassian.com", "atlassian.net"],
    names: ["jira", "atlassian"],
  },
  { icon: SvgConfluence, hosts: [], names: ["confluence"] },
  { icon: SvgFigma, hosts: ["figma.com"], names: ["figma"] },
  {
    icon: SvgHubSpot,
    hosts: ["hubspot.com", "hubapi.com"],
    names: ["hubspot"],
  },
  { icon: SvgZendesk, hosts: ["zendesk.com"], names: ["zendesk"] },
  { icon: SvgAsana, hosts: ["asana.com"], names: ["asana"] },
  { icon: SvgAirtable, hosts: ["airtable.com"], names: ["airtable"] },
  { icon: SvgBox, hosts: ["box.com"], names: ["box"] },
  {
    icon: SvgDropbox,
    hosts: ["dropbox.com", "dropboxapi.com"],
    names: ["dropbox"],
  },
  { icon: SvgClickUp, hosts: ["clickup.com"], names: ["clickup"] },
  { icon: SvgCoda, hosts: ["coda.io"], names: ["coda"] },
  { icon: SvgCloudflare, hosts: ["cloudflare.com"], names: ["cloudflare"] },
  { icon: SvgVercel, hosts: ["vercel.com"], names: ["vercel"] },
  { icon: SvgDatabricks, hosts: ["databricks.com"], names: ["databricks"] },
  {
    icon: SvgSnowflake,
    hosts: ["snowflakecomputing.com"],
    names: ["snowflake"],
  },
  { icon: SvgSalesforce, hosts: ["salesforce.com"], names: ["salesforce"] },
  { icon: SvgGong, hosts: ["gong.io"], names: ["gong"] },
  { icon: SvgFireflies, hosts: ["fireflies.ai"], names: ["fireflies"] },
  { icon: SvgFreshdesk, hosts: ["freshdesk.com"], names: ["freshdesk"] },
  {
    icon: SvgProductboard,
    hosts: ["productboard.com"],
    names: ["productboard"],
  },
  {
    icon: SvgGitBook,
    hosts: ["gitbook.com", "gitbook.io"],
    names: ["gitbook"],
  },
  { icon: SvgDiscord, hosts: ["discord.com"], names: ["discord"] },
  { icon: SvgZoom, hosts: ["zoom.us"], names: ["zoom"] },
  { icon: SvgGmail, hosts: ["gmail.googleapis.com"], names: ["gmail"] },
  { icon: SvgGoogleCalendar, hosts: [], names: ["google calendar"] },
  { icon: SvgGoogleDrive, hosts: [], names: ["google drive"] },
  { icon: SvgGoogleDocs, hosts: [], names: ["google docs"] },
  { icon: SvgGoogleSheets, hosts: [], names: ["google sheets"] },
  { icon: SvgGoogleSlides, hosts: [], names: ["google slides"] },
  { icon: SvgGoogleTasks, hosts: [], names: ["google tasks"] },
  {
    icon: SvgGoogle,
    hosts: ["googleapis.com", "google.com"],
    names: ["google"],
  },
  { icon: SvgOutlook, hosts: [], names: ["outlook"] },
  { icon: SvgTeams, hosts: [], names: ["teams"] },
  { icon: SvgSharePoint, hosts: ["sharepoint.com"], names: ["sharepoint"] },
  { icon: SvgOneDrive, hosts: [], names: ["onedrive"] },
  {
    icon: SvgMicrosoft,
    hosts: ["microsoft.com", "office.com"],
    names: ["microsoft"],
  },
  { icon: SvgAzure, hosts: ["azure.com"], names: ["azure"] },
  { icon: SvgAWS, hosts: ["amazonaws.com"], names: ["aws"] },
  {
    icon: SvgCalculatorLib,
    hosts: ["calculatorlib.com"],
    names: ["calculatorlib"],
  },
];

interface LogoSource {
  name: string;
  shape: IntegrationShape;
  server_url?: string | null;
}

/** The brand icon of a server host, then of a brand word in the name. */
function brandIcon(
  name: string,
  urls: readonly (string | null | undefined)[]
): IconFunctionComponent | undefined {
  for (const url of urls) {
    let host: string;
    try {
      host = new URL(url ?? "").hostname.toLowerCase();
    } catch {
      continue;
    }
    const brand = BRANDS.find((b) =>
      b.hosts.some((h) => host === h || host.endsWith(`.${h}`))
    );
    if (brand) return brand.icon;
  }
  const words = ` ${name.toLowerCase().replace(/[^a-z0-9]+/g, " ")} `;
  return BRANDS.find((b) => b.names.some((n) => words.includes(` ${n} `)))
    ?.icon;
}

export function integrationLogo(
  integration: LogoSource
): IconFunctionComponent {
  return (
    brandIcon(integration.name, [integration.server_url]) ??
    tintedIcon(
      INTEGRATION_SHAPE_ICONS[integration.shape],
      stableTint(integration.name)
    )
  );
}

/** The logo of a catalog entry: its brand, from its name or the URL of its
 * first product. */
export function catalogLogo(
  entry: Pick<CatalogIntegrationView, "name" | "products">
): IconFunctionComponent {
  return (
    brandIcon(entry.name, [entry.products[0]?.url]) ??
    tintedIcon(INTEGRATION_SHAPE_ICONS.mcp_server, stableTint(entry.name))
  );
}

/** The logo of a product of a catalog entry. A short product name takes the
 * first word of the entry's name, so Drive of Google Workspace is Google
 * Drive. The product URLs share the vendor's host, so they give no brand. */
export function catalogProductLogo(
  entry: Pick<CatalogIntegrationView, "name" | "products">,
  product: Pick<CatalogEntryProduct, "name">
): IconFunctionComponent {
  const vendor = entry.name.split(" ")[0] ?? "";
  return (
    brandIcon(product.name, []) ??
    brandIcon(`${vendor} ${product.name}`, []) ??
    catalogLogo(entry)
  );
}

/** An integration with the same logo is the same service. */
export function serverBrandLogo(
  name: string,
  url: string
): IconFunctionComponent | null {
  return brandIcon(name, [url]) ?? null;
}
