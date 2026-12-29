import { useCallback, useEffect, useRef } from "react";
import { useModal } from "@opal/components";

/**
 * Closes the dialog that calls it, for use after a request. It does nothing
 * once that dialog is gone: the owner's `toggle` then belongs to the dialog
 * that opened after it.
 */
export function useCloseDialog(): () => void {
  const { toggle } = useModal();
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  return useCallback(() => {
    if (mounted.current) toggle(false);
  }, [toggle]);
}
