"use client";

import { useNavigation } from "@opal/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Route } from "next";
import { useUnsavedChangesNavigation } from "@/providers/UnsavedChangesNavigationProvider";

interface UnsavedChangesGuardOptions {
  isDirty: boolean;
  onDiscard?: () => void;
}

export default function useUnsavedChangesGuard({
  isDirty,
  onDiscard,
}: UnsavedChangesGuardOptions) {
  const navigation = useNavigation();
  const { registerGuard } = useUnsavedChangesNavigation();
  const [confirmationOpen, setConfirmationOpen] = useState(false);
  const pendingNavigation = useRef<(() => void) | null>(null);
  // Set by allowUnload: the page saved its changes elsewhere and leaves now.
  const unloadAllowed = useRef(false);
  const onDiscardRef = useRef(onDiscard);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the discard callback current for a pending navigation
  useEffect(() => {
    onDiscardRef.current = onDiscard;
  }, [onDiscard]);

  const requestLeave = useCallback(
    (navigate: () => void) => {
      if (!isDirty) {
        navigate();
        return;
      }
      pendingNavigation.current = navigate;
      setConfirmationOpen(true);
    },
    [isDirty]
  );

  const cancelLeave = useCallback(() => {
    pendingNavigation.current = null;
    setConfirmationOpen(false);
  }, []);

  const discardAndLeave = useCallback(() => {
    const navigate = pendingNavigation.current;
    pendingNavigation.current = null;
    setConfirmationOpen(false);
    onDiscardRef.current?.();
    navigate?.();
  }, []);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- registers the leave guard with the navigation provider while dirty
  useEffect(() => {
    if (!isDirty) return;
    return registerGuard(requestLeave);
  }, [isDirty, registerGuard, requestLeave]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- drops a pending navigation when the form is saved or reset
  useEffect(() => {
    if (isDirty) return;
    pendingNavigation.current = null;
    setConfirmationOpen(false);
  }, [isDirty]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sets browser unload and link-click guards while the form is dirty
  useEffect(() => {
    if (!isDirty) return;

    function warnBeforeUnload(event: BeforeUnloadEvent) {
      if (unloadAllowed.current) return;
      event.preventDefault();
    }

    function guardInternalLink(event: MouseEvent) {
      if (
        event.defaultPrevented ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      ) {
        return;
      }
      const target = event.target;
      if (!(target instanceof Element)) return;
      const anchor = target.closest<HTMLAnchorElement>("a[href]");
      if (!anchor || anchor.target || anchor.hasAttribute("download")) return;

      const destination = new URL(anchor.href, window.location.href);
      const current = new URL(window.location.href);
      if (
        destination.origin !== current.origin ||
        (destination.pathname === current.pathname &&
          destination.search === current.search)
      ) {
        return;
      }

      event.preventDefault();
      requestLeave(() =>
        navigation.go(
          `${destination.pathname}${destination.search}${destination.hash}` as Route
        )
      );
    }

    window.addEventListener("beforeunload", warnBeforeUnload);
    document.addEventListener("click", guardInternalLink, true);
    return () => {
      window.removeEventListener("beforeunload", warnBeforeUnload);
      document.removeEventListener("click", guardInternalLink, true);
    };
  }, [isDirty, requestLeave, navigation]);

  /** Lets the next page unload go without a warning, such as a sign-in
   * redirect after the page saved a draft. */
  const allowUnload = useCallback(() => {
    unloadAllowed.current = true;
  }, []);

  return {
    allowUnload,
    confirmationOpen,
    requestLeave,
    cancelLeave,
    discardAndLeave,
  };
}
