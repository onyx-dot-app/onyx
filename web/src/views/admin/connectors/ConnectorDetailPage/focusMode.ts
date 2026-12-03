import { useCallback, useEffect, useRef, useState } from "react";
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
  // Two rows can open and close in one batch, so each change reads the latest key, not the render's.
  const openKeyRef = useRef<K | null>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- tells the parent the list lost focus when this list unmounts
  useEffect(() => () => onFocusChange?.(false), [onFocusChange]);

  const update = useCallback(
    (next: K | null) => {
      const wasFocused = openKeyRef.current !== null;
      openKeyRef.current = next;
      setOpenKey(next);
      if (wasFocused !== (next !== null)) onFocusChange?.(next !== null);
    },
    [onFocusChange]
  );
  const setOpen = useCallback(
    (key: K, open: boolean) => {
      const current = openKeyRef.current;
      update(open ? key : current === key ? null : current);
    },
    [update]
  );
  // A list that loses its open row, to polling or paging, drops the focus with it.
  const retain = useCallback(
    (keys: readonly K[]) => {
      const current = openKeyRef.current;
      if (current !== null && !keys.includes(current)) update(null);
    },
    [update]
  );

  return {
    focused: openKey !== null,
    isOpen: (key: K) => openKey === key,
    isDimmed: (key: K) => openKey !== null && openKey !== key,
    setOpen,
    retain,
  };
}
