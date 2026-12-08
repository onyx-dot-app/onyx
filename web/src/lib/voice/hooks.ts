"use client";

import { useEffect, useState } from "react";

/**
 * Whether the user has blocked this site's microphone in the browser. False
 * while the browser has not asked yet: the first recording asks. False too
 * when the browser cannot tell.
 */
export function useMicBlocked(): boolean {
  const [blocked, setBlocked] = useState(false);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- subscribes to the browser microphone permission status
  useEffect(() => {
    let status: PermissionStatus | null = null;
    let stale = false;

    // Some browsers do not know the "microphone" name and reject.
    navigator.permissions
      ?.query({ name: "microphone" as PermissionName })
      .then((result) => {
        if (stale) return;
        status = result;
        setBlocked(result.state === "denied");
        result.onchange = () => setBlocked(result.state === "denied");
      })
      .catch(() => {});

    return () => {
      stale = true;
      if (status) status.onchange = null;
    };
  }, []);

  return blocked;
}
