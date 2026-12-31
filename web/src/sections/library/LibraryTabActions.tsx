"use client";

import {
  createContext,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";

interface TabActionsValue {
  slot: HTMLElement | null;
  setSlot: (slot: HTMLElement | null) => void;
}

const TabActionsContext = createContext<TabActionsValue>({
  slot: null,
  setSlot: () => undefined,
});

interface ChildrenProps {
  children: ReactNode;
}

/** Joins the end of the tab strip to the page that puts its actions there. */
export function LibraryTabActionsProvider({ children }: ChildrenProps) {
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  const value = useMemo(() => ({ slot, setSlot }), [slot]);
  return (
    <TabActionsContext.Provider value={value}>
      {children}
    </TabActionsContext.Provider>
  );
}

/** The place at the end of the tab strip. */
export function LibraryTabActionsSlot() {
  const { setSlot } = useContext(TabActionsContext);
  return <div ref={setSlot} className="shrink-0 self-center" />;
}

/** Shows the open page's actions at the end of the tab strip. */
export function LibraryTabActions({ children }: ChildrenProps) {
  const { slot } = useContext(TabActionsContext);
  return slot && createPortal(children, slot);
}
