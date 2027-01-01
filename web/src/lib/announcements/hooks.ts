"use client";

import { useRef, useState } from "react";
import useSWR from "swr";
import type { PaginatedNotifications } from "@onyx-ai/shared/api";
import { ANNOUNCEMENTS, type Announcement } from "@/lib/announcements/registry";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { dismissNotification } from "@/lib/notifications/api";
import { SWR_KEYS } from "@/lib/swr-keys";

/** The announcement to show now, at most one for each page load. `enabled`
 * says whether the page can show one. */
export function useAnnouncement(enabled: boolean) {
  const [dismissed, setDismissed] = useState(false);
  const sent = useRef(false);
  const { data } = useSWR<PaginatedNotifications>(
    enabled && !dismissed ? SWR_KEYS.productAnnouncements : null,
    errorHandlingFetcher,
    { revalidateOnFocus: false, revalidateOnReconnect: false }
  );
  const open = new Map(
    (data?.notifications ?? [])
      .filter((row) => !row.dismissed)
      .map((row) => [row.additional_data?.feature, row.id])
  );
  const announcement = ANNOUNCEMENTS.find(({ id }) => open.has(id)) ?? null;
  const notificationId = announcement && open.get(announcement.id);

  return {
    announcement: enabled && !dismissed ? announcement : null,
    dismiss: () => {
      setDismissed(true);
      // The close button of a modal calls this twice: as a button and as a
      // change of the modal.
      if (notificationId == null || sent.current) return;
      sent.current = true;
      // After a failure it shows again on the next page load.
      dismissNotification(notificationId).catch((error) =>
        console.error("Failed to dismiss the announcement:", error)
      );
    },
  };
}
