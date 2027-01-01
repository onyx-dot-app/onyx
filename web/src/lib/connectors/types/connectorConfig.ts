/** The `connector_specific_config` shape of each source. */

export interface GithubConfig {
  repo_owner: string;
  repositories: string; // Comma-separated list of repository names
  include_prs: boolean;
  include_issues: boolean;
  include_files: boolean;
  branch?: string;
}

export interface GitlabConfig {
  project_owner: string;
  project_name: string;
  include_mrs: boolean;
  include_issues: boolean;
}

export enum OneDriveScope {
  General = "general",
  Specific = "specific",
}

export interface OneDriveConfig {
  users: string[];
  excluded_paths: string[];
  treat_organization_link_as_public: boolean;
  authority_host: string;
  graph_api_host: string;
  ru_per_minute?: number;
}

export interface GmailConfig {
  index_collaborative_inboxes?: boolean;
  collaborative_inbox_groups?: string[];
}

export interface ConfluenceConfig {
  wiki_base: string;
  space?: string;
  page_id?: string;
  is_cloud?: boolean;
  index_recursively?: boolean;
  cql_query?: string;
  include_attachments?: boolean;
}

export interface JiraConfig {
  jira_project_url: string;
  project_key?: string;
  comment_email_blacklist?: string[];
  jql_query?: string;
}

export interface JiraServiceManagementConfig {
  jsm_base_url: string;
  scoped_token?: boolean;
  project_key?: string;
  service_desk_id?: string;
  include_internal_comments?: boolean;
  include_attachments?: boolean;
  comment_email_blacklist?: string[];
}

export interface SalesforceConfig {
  requested_objects?: string[];
}

export interface SharepointConfig {
  sites?: string[];
  include_site_pages?: boolean;
  treat_sharing_link_as_public?: boolean;
  include_site_documents?: boolean;
  authority_host?: string;
  graph_api_host?: string;
  sharepoint_domain_suffix?: string;
  ru_per_minute?: number;
}

export interface TeamsConfig {
  teams?: string[];
  include_attachments?: boolean;
  include_inline_images?: boolean;
  include_meeting_transcripts?: boolean;
  include_meeting_chats?: boolean;
  meeting_organizers?: string[];
  authority_host?: string;
  graph_api_host?: string;
  ru_per_minute?: number;
}

export interface CanvasConfig {
  canvas_base_url: string;
}

export interface SlackConfig {
  workspace: string;
  channels?: string[];
  channel_regex_enabled?: boolean;
  exclude_channels?: string[];
  exclude_channel_regex_enabled?: boolean;
  include_bot_messages?: boolean;
}

export interface FileConfig {
  file_locations: string[];
  file_names: string[];
  zip_metadata_file_id: string | null;
}

export interface ZulipConfig {
  realm_name: string;
  realm_url: string;
}

export interface ClickupConfig {
  connector_type: "list" | "folder" | "space" | "workspace";
  connector_ids?: string[];
  retrieve_task_comments: boolean;
}

export interface GoogleSitesConfig {
  zip_path: string;
  base_url: string;
}

export interface S3Config {
  bucket_type: "s3";
  bucket_name: string;
  prefix: string;
  endpoint_url?: string;
  virtual_hosted_style?: boolean;
}

export interface R2Config {
  bucket_type: "r2";
  bucket_name: string;
  prefix: string;
  european_residency?: boolean;
}

/** A stored connector setting: the JSON the form saved. */
export type ConfigValue =
  | string
  | number
  | boolean
  | null
  | undefined
  | ConfigValue[]
  | { [key: string]: ConfigValue };

export type ConfigEntries = Record<string, ConfigValue>;
