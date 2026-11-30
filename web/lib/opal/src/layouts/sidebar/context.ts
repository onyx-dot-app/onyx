"use client";

import { createContext, useContext } from "react";

/**
 * Effective fold state of the enclosing sidebar, provided by `SidebarRoot`.
 *
 * This is the value `SidebarRoot` derives from the raw `useSidebarState`
 * fold state — it accounts for the mobile and small-screen overlays, and for
 * a non-foldable sidebar, which never folds on desktop.
 *
 * The default is `false`, so a component outside any `SidebarRoot` reads as
 * unfolded. `SidebarTab` is used for page-level tab navigation as well as in
 * sidebars, and those tabs must not collapse when the app sidebar folds.
 */
export const SidebarFoldedContext = createContext(false);

/** Fold state of the enclosing sidebar. `false` outside a `SidebarRoot`. */
export function useSidebarFolded(): boolean {
  return useContext(SidebarFoldedContext);
}

/** Pointer handlers a rail tab spreads to peek its sidebar. */
export interface SidebarPeekHandlers {
  onPointerEnter?: (event: React.PointerEvent<HTMLElement>) => void;
  onPointerLeave?: (event: React.PointerEvent<HTMLElement>) => void;
}

/** Provided by a railed `SidebarRoot`. */
export const SidebarPeekContext = createContext<
  (key: string) => SidebarPeekHandlers
>(() => ({}));

/**
 * Returns the handlers that make a rail tab peek: while the sidebar is
 * folded, hovering the tab shows its sidebar beside the rail. Spread them on
 * the tab's wrapper: `<div {...peek("agents")}>`. Outside a railed root, and
 * where peeking is off, the handlers are empty.
 */
export function useSidebarPeek(): (key: string) => SidebarPeekHandlers {
  return useContext(SidebarPeekContext);
}

/**
 * Whether a tab's label tooltip is off: a rail tab that peeks shows its
 * sidebar instead of its name. Provided by `SidebarLayouts.RailPeek`.
 */
export const SidebarLabelTooltipOffContext = createContext(false);
