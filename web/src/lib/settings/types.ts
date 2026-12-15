import type { PlaygroundRestrictedFeature } from "@/lib/playground/types";
import { Tier } from "@/lib/tiers/types";
import type { Notification } from "@/lib/notifications/types";
import type { Locale } from "@/i18n/config";

export enum ApplicationStatus {
  PAYMENT_REMINDER = "payment_reminder",
  GATED_ACCESS = "gated_access",
  ACTIVE = "active",
  SEAT_LIMIT_EXCEEDED = "seat_limit_exceeded",
  // Playground only: the week after the trial, before the data is deleted.
  READ_ONLY = "read_only",
}

export enum QueryHistoryType {
  DISABLED = "disabled",
  ANONYMIZED = "anonymized",
  NORMAL = "normal",
}

export enum PluginPublishingPolicy {
  OPEN = "OPEN",
  REQUIRES_REVIEW = "REQUIRES_REVIEW",
  OFF = "OFF",
}

// Which plugins' hooks run, like Claude Code's allowManagedHooksOnly and
// disableAllHooks.
export enum PluginHooksPolicy {
  ALL = "ALL",
  ORG_INSTALLED = "ORG_INSTALLED",
  OFF = "OFF",
}

export interface Settings {
  anonymous_user_enabled: boolean;
  invite_only_enabled: boolean;
  anonymous_user_path?: string;
  maximum_chat_retention_days?: number | null;
  company_name?: string | null;
  company_description?: string | null;
  notifications: Notification[];
  needs_reindexing: boolean;
  gpu_enabled: boolean;
  application_status: ApplicationStatus;
  auto_scroll: boolean;
  temperature_override_enabled: boolean;
  reasoning_override_enabled?: boolean;
  // Model selector shows one flat list instead of per-provider groups.
  hide_provider_grouping?: boolean;

  model_routing_enabled?: boolean;
  model_routing_model_configuration_id?: number | null;
  query_history_type: QueryHistoryType;

  // Visibility-only: hides the sidebar page; query-history APIs + recording stay on.
  hide_query_history_from_admin_panel?: boolean;

  deep_research_enabled?: boolean;
  multi_model_chat_enabled?: boolean;
  search_ui_enabled?: boolean;
  auto_detect_search_filters?: boolean;

  image_extraction_and_analysis_enabled?: boolean;

  // Global limit on indexing embedding requests; null means no limit
  embedding_rate_limit_requests?: number | null;
  embedding_rate_limit_period_seconds?: number;

  user_knowledge_enabled?: boolean;
  user_file_max_upload_size_mb?: number | null;
  file_token_count_threshold_k?: number | null;

  show_extra_connectors?: boolean;

  disable_default_assistant?: boolean;

  // Admin switch for the chat browser: the agent's browser tools and the
  // live view in the chat panel.
  browser_enabled?: boolean;
  // Workspace-wide switch for user memory. Off, chats neither read nor
  // update memory, no daily dream tidies it, and the user settings hide
  // memory.
  memory_enabled?: boolean;
  chrome_browser_enabled?: boolean;
  // The chat browser is on and chat sandboxes exist on this deployment.
  chat_browser_available?: boolean;
  // The user's chats can use the user's own Chrome (the Onyx extension)
  chrome_browser_available?: boolean;

  // Workspace UI language for users without a stored language of their own.
  default_language: Locale;

  llm_gateway_enabled?: boolean;

  oauth_provider_enabled?: boolean;

  plugin_publishing?: PluginPublishingPolicy;
  plugin_hooks?: PluginHooksPolicy;
  plugin_sharing?: boolean;

  ee_features_enabled?: boolean;
  tier?: Tier;

  // Seat usage - populated when seat limit is exceeded
  seat_count?: number | null;
  used_seats?: number | null;

  vector_db_enabled?: boolean;

  // HIDE_ONYX_BRANDING env var, honored only on the Enterprise tier.
  hide_onyx_branding?: boolean;

  // True when hooks are available: single-tenant deployments only.
  hooks_enabled?: boolean;

  is_playground?: boolean;
  // The features the playground restricts. Empty off the playground.
  playground_restrictions?: PlaygroundRestrictedFeature[];
  // The playground trial: when it ends and when the data is deleted after the
  // read-only week (ISO 8601), the cal.com booking link for "Talk to sales",
  // and whether a lead can be emailed. Unset off the playground.
  playground_trial_end?: string | null;
  playground_delete_at?: string | null;
  playground_sales_cal_link?: string | null;
  playground_sales_email_enabled?: boolean;

  version?: string | null;
  commit?: string | null;
  commit_date?: string | null;
  git_ref?: string | null;
  // Hard ceiling for user_file_max_upload_size_mb, derived from env var.
  max_allowed_upload_size_mb?: number;

  default_pruning_freq?: number;
  default_refresh_freq?: number;
  default_user_file_max_upload_size_mb?: number;
  default_file_token_count_threshold_k?: number;

  is_containerized?: boolean;

  // PostHog client key + host for the web app; null = analytics off.
  posthog_key?: string | null;
  posthog_host?: string | null;
}

export interface NavigationItem {
  link: string;
  icon?: string;
  svg_logo?: string;
  title: string;
}

export interface EnterpriseSettings {
  application_name: string | null;
  use_custom_logo: boolean;
  use_custom_logotype: boolean;
  logo_display_style: "logo_and_name" | "logo_only" | "name_only" | null;

  custom_nav_items: NavigationItem[];

  custom_lower_disclaimer_content: string | null;
  custom_header_content: string | null;
  two_lines_for_chat_header: boolean | null;
  custom_popup_header: string | null;
  custom_popup_content: string | null;
  enable_consent_screen: boolean | null;
  consent_screen_prompt: string | null;
  show_first_visit_notice: boolean | null;
  custom_greeting_message: string | null;
  custom_login_subtitle: string | null;

  custom_help_link_url: string | null;
  custom_help_link_label: string | null;

  theme_background_color: string | null;
  theme_text_color: string | null;
  theme_primary_color: string | null;
  theme_accent_color: string | null;
  theme_sidebar_color: string | null;
}

/**
 * Strip the derived/frontend-only fields from an `AppSettings` object,
 * returning only the plain `Settings` slice safe to send to the backend.
 */
export function toSettings({
  enterprise: _enterprise,
  appName: _appName,
  vectorDbEnabled: _vectorDbEnabled,
  isLoading: _isLoading,
  error: _error,
  ...core
}: AppSettings): Settings {
  return core;
}

/**
 * The fully-derived application settings object returned by `useSettings()`.
 *
 * Extends `Settings` with enterprise data and pre-computed derived fields so
 * callers never have to fetch enterprise settings separately or re-derive
 * values like `appName`.
 */
export interface AppSettings extends Settings {
  /** Raw enterprise settings — null when EE is disabled or not yet loaded. */
  enterprise: EnterpriseSettings | null;
  /** Resolved display name: enterprise.application_name || "Onyx". */
  appName: string;
  /**
   * URL of the logo image to render, or `null` to use the default Onyx SVG.
   * Includes a cache-buster that updates whenever enterprise settings are
   * revalidated, forcing the browser to re-fetch after an admin uploads a
   * new logo.
   */
  logoUrl: string | null;
  /** False when DISABLE_VECTOR_DB is set server-side. */
  vectorDbEnabled: boolean;
  isLoading: boolean;
  error: Error | undefined;
}
