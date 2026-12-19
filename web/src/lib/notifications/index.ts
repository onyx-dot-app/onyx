import { isAppRoute, type Navigation } from "@opal/navigation";
import { SvgAlertCircle, SvgAlertTriangle, SvgBullhorn } from "@opal/icons";
import type { IconProps } from "@opal/types";
import { NotificationType } from "@/lib/notifications/types";

export function isExternalLink(link: string): boolean {
  return link.startsWith("http://") || link.startsWith("https://");
}

export function openNotificationLink(
  link: string,
  navigation: Navigation
): void {
  if (isExternalLink(link)) {
    window.open(link, "_blank", "noopener,noreferrer");
    return;
  }
  if (!isAppRoute(link)) {
    console.error("Ignoring notification link with unsupported format:", link);
    return;
  }
  navigation.go(link);
}

export function getNotificationIcon(
  notifType: string
): React.FunctionComponent<IconProps> {
  switch (notifType) {
    case NotificationType.PERSONA_SHARED:
    case NotificationType.REINDEX:
    case NotificationType.ASSISTANT_FILES_READY:
    case NotificationType.CONNECTOR_REPEATED_ERRORS:
    case NotificationType.CONNECTOR_INVALID:
    case NotificationType.SCHEDULED_TASK_PRE_APPROVED_ACTION:
    case NotificationType.SCHEDULED_TASK_TRANSFERRED:
    case NotificationType.SKILL_REVIEW_DENIED:
      return SvgAlertCircle;

    case NotificationType.TRIAL_ENDS_TWO_DAYS:
    case NotificationType.LICENSE_EXPIRY_WARNING:
    case NotificationType.SCHEDULED_TASK_FAILED:
    case NotificationType.SCHEDULED_TASK_AWAITING_APPROVAL:
    case NotificationType.SCHEDULED_TASK_NEEDS_SIGN_IN:
    case NotificationType.SCHEDULED_TASK_INTEGRATION_REMOVED:
    case NotificationType.SCHEDULED_TASK_PAUSED:
    case NotificationType.SCHEDULED_TASK_OWNER_CANNOT_CHAT:
    case NotificationType.OPENSEARCH_CLUSTER_ISSUE:
    case NotificationType.SPENDING_LIMIT_ALERT:
      return SvgAlertTriangle;

    case NotificationType.RELEASE_NOTES:
    case NotificationType.FEATURE_ANNOUNCEMENT:
    case NotificationType.SYSTEM_ANNOUNCEMENT:
      return SvgBullhorn;

    default:
      return SvgAlertCircle;
  }
}
