import { useCallback, useEffect, useState } from "react";
import { cn } from "@opal/utils";

/** Fades content back while a row's stage or check details are open. */
export function focusDimClass(dimmed: boolean): string {
  return cn("transition-opacity", dimmed && "opacity-50");
}

/** The row whose details are open in a list: it stays in front while the other rows step back. */
export function useFocusedRow<K extends string | number>(
  onFocusChange?: (focused: boolean) => void
) {
  const [openKey, setOpenKey] = useState<K | null>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reports the committed focus state after the row and its popover update
  useEffect(() => {
    onFocusChange?.(openKey !== null);
  }, [openKey, onFocusChange]);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- tells the parent the list lost focus when this list unmounts
  useEffect(() => () => onFocusChange?.(false), [onFocusChange]);

  const setOpen = useCallback((key: K, open: boolean) => {
    setOpenKey((current) => (open ? key : current === key ? null : current));
  }, []);
  // A list that loses its open row, to polling or paging, drops the focus with it.
  const retain = useCallback((keys: readonly K[]) => {
    setOpenKey((current) =>
      current !== null && !keys.includes(current) ? null : current
    );
  }, []);

  return {
    focused: openKey !== null,
    isOpen: (key: K) => openKey === key,
    isDimmed: (key: K) => openKey !== null && openKey !== key,
    setOpen,
    retain,
  };
}
