export enum NotificationType {
  PERSONA_SHARED = "persona_shared",
  REINDEX = "reindex",
  ASSISTANT_FILES_READY = "assistant_files_ready",
  CONNECTOR_REPEATED_ERRORS = "connector_repeated_errors",
  CONNECTOR_INVALID = "connector_invalid",
  SCHEDULED_TASK_PRE_APPROVED_ACTION = "scheduled_task_pre_approved_action",
  SKILL_REVIEW_DENIED = "skill_review_denied",

  TRIAL_ENDS_TWO_DAYS = "two_day_trial_ending",
  LICENSE_EXPIRY_WARNING = "license_expiry_warning",
  SCHEDULED_TASK_FAILED = "scheduled_task_failed",
  SCHEDULED_TASK_AWAITING_APPROVAL = "scheduled_task_awaiting_approval",
  SCHEDULED_TASK_NEEDS_SIGN_IN = "scheduled_task_needs_sign_in",
  SCHEDULED_TASK_INTEGRATION_REMOVED = "scheduled_task_integration_removed",
  SCHEDULED_TASK_PAUSED = "scheduled_task_paused",
  OPENSEARCH_CLUSTER_ISSUE = "opensearch_cluster_issue",
  SPENDING_LIMIT_ALERT = "spending_limit_alert",
  HOSTED_PAGE_EXPIRING = "hosted_page_expiring",
  HOSTED_PAGE_HANDED_OVER = "hosted_page_handed_over",
  HOSTED_PAGE_REQUESTS_CHANGED = "hosted_page_requests_changed",

  RELEASE_NOTES = "release_notes",
  FEATURE_ANNOUNCEMENT = "feature_announcement",
  SYSTEM_ANNOUNCEMENT = "system_announcement",
  PRODUCT_ANNOUNCEMENT = "product_announcement",
}

// INFO renders in the bell popover only; WARNING/ERROR also as a banner.
// Declared in ascending loudness.
export enum NotificationSeverity {
  INFO = "info",
  WARNING = "warning",
  ERROR = "error",
}

export interface Notification {
  id: number;
  notif_type: NotificationType;
  severity: NotificationSeverity;
  title: string;
  description: string | null;
  dismissed: boolean;
  first_shown: string;
  last_shown: string;
  additional_data?: {
    persona_id?: number;
    link?: string;
    version?: string; // For release notes notifications
    [key: string]: any;
  } | null;
}

export interface NotificationsResponse {
  notifications: Notification[];
  total_items: number;
  undismissed_count: number;
  page_num: number;
  page_size: number;
  has_more: boolean;
}
