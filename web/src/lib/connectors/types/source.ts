/**
 * The sources a connector can index, and the sets carved out of them.
 *
 * These live with the connectors library rather than in the shared types
 * grab-bag: everything here is about what a connector can point at, and
 * nothing outside the connector surface defines a source.
 */

import type { FC } from "react";

export enum ValidSources {
  Web = "web",
  GitHub = "github",
  GitLab = "gitlab",
  Slack = "slack",
  GoogleDrive = "google_drive",
  Gmail = "gmail",
  Bookstack = "bookstack",
  Outline = "outline",
  Confluence = "confluence",
  Jira = "jira",
  JiraServiceManagement = "jira_service_management",
  Productboard = "productboard",
  Slab = "slab",
  Coda = "coda",
  Notion = "notion",
  Guru = "guru",
  Gong = "gong",
  Zulip = "zulip",
  Linear = "linear",
  Hubspot = "hubspot",
  Document360 = "document360",
  File = "file",
  UserFile = "user_file",
  ChatArtifact = "chat_artifact",
  GoogleSites = "google_sites",
  Loopio = "loopio",
  Box = "box",
  Dropbox = "dropbox",
  Discord = "discord",
  Salesforce = "salesforce",
  Sharepoint = "sharepoint",
  OneDrive = "onedrive",
  Teams = "teams",
  Outlook = "outlook",
  Zendesk = "zendesk",
  Discourse = "discourse",
  Axero = "axero",
  Clickup = "clickup",
  Wikipedia = "wikipedia",
  Mediawiki = "mediawiki",
  Asana = "asana",
  S3 = "s3",
  R2 = "r2",
  GoogleCloudStorage = "google_cloud_storage",
  Xenforo = "xenforo",
  OciStorage = "oci_storage",
  NotApplicable = "not_applicable",
  IngestionApi = "ingestion_api",
  Freshdesk = "freshdesk",
  Fireflies = "fireflies",
  Egnyte = "egnyte",
  Airtable = "airtable",
  Gitbook = "gitbook",
  Highspot = "highspot",
  DrupalWiki = "drupal_wiki",
  Imap = "imap",
  Bitbucket = "bitbucket",
  TestRail = "testrail",
  Braintrust = "braintrust",
  Lumapps = "lumapps",
  YouTrack = "youtrack",
  AzureDatalake = "azure_datalake",
  Smb = "smb",
  Canvas = "canvas",
  Zoom = "zoom",

  // Files of the former user library, kept for stored documents
  CraftFile = "craft_file",

  // Federated Connectors
  FederatedSlack = "federated_slack",
}

export const federatedSourceToRegularSource = (
  maybeFederatedSource: ValidSources
): ValidSources => {
  if (maybeFederatedSource === ValidSources.FederatedSlack) {
    return ValidSources.Slack;
  }
  return maybeFederatedSource;
};

export const validAutoSyncSources = [
  ValidSources.Confluence,
  ValidSources.Jira,
  ValidSources.JiraServiceManagement,
  ValidSources.GoogleDrive,
  ValidSources.Gmail,
  ValidSources.Slack,
  ValidSources.Salesforce,
  ValidSources.GitHub,
  ValidSources.Sharepoint,
  ValidSources.Teams,
  ValidSources.Outlook,
  ValidSources.Canvas,
  ValidSources.Box,
  ValidSources.OneDrive,
  ValidSources.Zoom,
  ValidSources.Linear,
  ValidSources.Hubspot,
  ValidSources.YouTrack,
  ValidSources.AzureDatalake,
  ValidSources.Egnyte,
  ValidSources.Zendesk,
  ValidSources.Smb,
] as const;

// Create a type from the array elements
export type ValidAutoSyncSource = (typeof validAutoSyncSources)[number];

export type ConfigurableSources = Exclude<
  ValidSources,
  | ValidSources.NotApplicable
  | ValidSources.IngestionApi
  | ValidSources.FederatedSlack // is part of ValiedSources.Slack
  | ValidSources.UserFile
  | ValidSources.ChatArtifact // Files published in chat, indexed by the server
  | ValidSources.CraftFile // User Library - managed through dedicated UI
>;

export const oauthSupportedSources: ConfigurableSources[] = [
  ValidSources.Slack,
  // NOTE: temporarily disabled until our GDrive App is approved
  // ValidSources.GoogleDrive,
  ValidSources.Confluence,
];

export type OAuthSupportedSource = (typeof oauthSupportedSources)[number];

/** The catalog section a source is listed under. */
export enum SourceCategory {
  Wiki = "Knowledge Base & Wikis",
  Storage = "Cloud Storage",
  TicketingAndTaskManagement = "Ticketing & Task Management",
  Messaging = "Messaging",
  Meetings = "Meetings",
  Sales = "Sales",
  CodeRepository = "Code Repository",
  AiObservability = "AI & Observability",
  Other = "Other",
}

export interface SourceMetadata {
  icon: FC<{ size?: number; className?: string }>;
  displayName: string;
  category: SourceCategory;
  shortDescription?: string;
  internalName: ValidSources;
  adminUrl: string;
  isPopular?: boolean;
  oauthSupported?: boolean;
  federated?: boolean;
  federatedTooltip?: string;
  selfHostedOnly?: boolean;
  uniqueKey?: string;
  searchAliases?: string[];
  // For federated connectors, this stores the base source type for the icon
  baseSourceType?: ValidSources;
}
