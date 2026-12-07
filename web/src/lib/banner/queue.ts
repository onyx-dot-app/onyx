// Pure queue-building logic for the banner card, kept free of hooks and
// browser dependencies so it can be unit tested directly.

import {
  NotificationSeverity,
  NotificationType,
  type Notification,
} from "@/lib/notifications/types";

export interface BannerQueueItem {
  notification: Notification;
  ids: number[];
  count: number;
}

function severityRank(notification: Notification): number {
  return Object.values(NotificationSeverity).indexOf(notification.severity);
}

function byUrgency(a: Notification, b: Notification): number {
  return (
    severityRank(b) - severityRank(a) ||
    new Date(b.last_shown).getTime() - new Date(a.last_shown).getTime()
  );
}

export function buildBannerQueue(
  notifications: Notification[],
  isHidden: (notification: Notification) => boolean
): BannerQueueItem[] {
  const byType = new Map<NotificationType, BannerQueueItem>();
  for (const notification of notifications
    .filter((n) => !isHidden(n))
    .sort(byUrgency)) {
    const slot = byType.get(notification.notif_type);
    if (slot) {
      slot.ids.push(notification.id);
      slot.count += 1;
    } else {
      byType.set(notification.notif_type, {
        notification,
        ids: [notification.id],
        count: 1,
      });
    }
  }
  return Array.from(byType.values());
}
