import {
  SvgAirtable,
  SvgAsana,
  SvgAWS,
  SvgAzure,
  SvgBitbucket,
  SvgBox,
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
  SvgGoogleDrive,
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
import { appType, getAppTypeLogo } from "@/lib/integrations/registry";
import type { IntegrationShape } from "@/lib/integrations/types";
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
];

function hostOf(url: string): string | null {
  try {
    return new URL(url).hostname.toLowerCase();
  } catch {
    return null;
  }
}

function brandOfHost(host: string): Brand | undefined {
  return BRANDS.find((brand) =>
    brand.hosts.some((h) => host === h || host.endsWith(`.${h}`))
  );
}

function brandOfName(name: string): Brand | undefined {
  const words = ` ${name.toLowerCase().replace(/[^a-z0-9]+/g, " ")} `;
  return BRANDS.find((brand) =>
    brand.names.some((brandName) => words.includes(` ${brandName} `))
  );
}

interface LogoSource {
  name: string;
  shape: IntegrationShape;
  preset_id: string | null;
  server_url?: string | null;
  service_urls?: readonly string[];
}

/** The brand icon of a server host, then of a brand word in the name. */
function brandIcon(
  name: string,
  urls: readonly (string | null)[]
): IconFunctionComponent | undefined {
  for (const url of urls) {
    const host = url ? hostOf(url) : null;
    const brand = host ? brandOfHost(host) : undefined;
    if (brand) return brand.icon;
  }
  return brandOfName(name)?.icon;
}

export function integrationLogo(
  integration: LogoSource
): IconFunctionComponent {
  const preset = appType(integration.preset_id);
  if (preset !== "CUSTOM") return getAppTypeLogo(preset);
  // With no brand, the type icon takes a tint from the skill palette.
  return (
    brandIcon(integration.name, [
      integration.server_url ?? null,
      ...(integration.service_urls ?? []),
    ]) ??
    tintedIcon(
      INTEGRATION_SHAPE_ICONS[integration.shape],
      stableTint(integration.name)
    )
  );
}

/** An integration with the same logo is the same service. */
export function serverBrandLogo(
  name: string,
  url: string
): IconFunctionComponent | null {
  return brandIcon(name, [url]) ?? null;
}
