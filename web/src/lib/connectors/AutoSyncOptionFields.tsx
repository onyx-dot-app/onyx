import type { ValidAutoSyncSource } from "@/lib/connectors/types/source";

interface AutoSyncConfig {
  fields?: Record<
    string,
    {
      label: string;
      subtext: string;
    }
  >;
}

export const autoSyncConfigBySource: Record<
  ValidAutoSyncSource,
  AutoSyncConfig
> = {
  box: {},
  confluence: {},
  jira: {},
  google_drive: {},
  gmail: {},
  github: {},
  slack: {},
  salesforce: {},
  sharepoint: {},
  teams: {},
  outlook: {},
  canvas: {},
  onedrive: {},
  zoom: {},
  linear: {},
  hubspot: {},
  youtrack: {},
  azure_datalake: {},
  egnyte: {},
  zendesk: {},
};
