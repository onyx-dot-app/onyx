"use client";

import React, { useContext, useEffect, useRef, useState } from "react";
import { useOptionalScrollContainer } from "@/lib/chatScroll/components/ScrollContainerContext";
import { DynamicConversationsContext } from "@/providers/AppearancePreferencesProvider";
import { useResizeObserver } from "@opal/hooks";

/** Placeholder height of a row that has never been measured. */
export const ESTIMATED_ROW_HEIGHT_PX = 320;

export interface WindowedRowProps {
  /** DOM id. The placeholder keeps it, so anchors still resolve. */
  id: string;
  className?: string;
  /** Keep the row mounted, however far it is from the viewport. */
  pinned?: boolean;
  /** Mount on the first render, before the row is known to be near the viewport. */
  initiallyMounted?: boolean;
  /** Last measured height of each row, by id. Shared by the rows of one list. */
  heightCache: Map<string, number>;
  children: React.ReactNode;
}

/**
 * A row of a long scrolling list that mounts its content only while the row
 * is near the scroll container's viewport (see `observeNearViewport`). Away from
 * it, the row is an empty placeholder at its last measured height.
 *
 * When a row above the viewport changes height (a placeholder mounts, or
 * mounted content grows), what is on screen must stay still. Browsers with
 * native scroll anchoring (`overflow-anchor`) do this themselves. In others,
 * the row moves the scroll position by the same amount.
 *
 * A row that holds focus stays mounted. Outside a ChatScrollContainer, or
 * with dynamic conversations off (`DynamicConversationsContext`), the row
 * always renders its content.
 */
// The rows of each list (keyed by its height cache) whose content is mounted.
// A row that remounts, such as when an older page regroups the turns, starts
// mounted again instead of showing its placeholder until it is observed.
const mountedRowsByList = new WeakMap<Map<string, number>, Set<string>>();

function mountedRows(heightCache: Map<string, number>): Set<string> {
  let rows = mountedRowsByList.get(heightCache);
  if (!rows) {
    rows = new Set();
    mountedRowsByList.set(heightCache, rows);
  }
  return rows;
}

export default function WindowedRow({
  id,
  className,
  pinned = false,
  initiallyMounted = false,
  heightCache,
  children,
}: WindowedRowProps) {
  const scrollContainer = useOptionalScrollContainer();
  const dynamicConversations = useContext(DynamicConversationsContext);
  const scrollContainerRef = scrollContainer?.scrollContainerRef;
  const observeNearViewport = scrollContainer?.observeNearViewport;
  const rowRef = useRef<HTMLDivElement>(null);
  const hasFocusRef = useRef(false);
  const [startsMounted] = useState(
    () => initiallyMounted || mountedRows(heightCache).has(id)
  );
  const isIntersectingRef = useRef(startsMounted);
  const [nearViewport, setNearViewport] = useState(startsMounted);

  const mounted =
    !scrollContainer || !dynamicConversations || pinned || nearViewport;

  // An unmount keeps the record, so the row's next mount starts mounted.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- records the row's mount state in the module-level mounted rows store
  useEffect(() => {
    if (mounted) mountedRows(heightCache).add(id);
    else mountedRows(heightCache).delete(id);
  }, [mounted, heightCache, id]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- IntersectionObserver subscription that mounts the row near the viewport
  useEffect(() => {
    const row = rowRef.current;
    if (!observeNearViewport || !dynamicConversations || !row) return;

    return observeNearViewport(row, (near) => {
      isIntersectingRef.current = near;
      if (near) setNearViewport(true);
      else if (!hasFocusRef.current) setNearViewport(false);
    });
  }, [observeNearViewport, dynamicConversations]);

  // Caches the row height and corrects the scroll position. Resize callbacks
  // run after layout and before paint, so the correction is never painted.
  const previousHeightRef = useRef<number | null>(null);
  useResizeObserver(rowRef, () => {
    const root = scrollContainerRef?.current;
    const row = rowRef.current;
    if (!root || !row) return;
    const height = row.offsetHeight;
    const delta = height - (previousHeightRef.current ?? height);
    previousHeightRef.current = height;
    heightCache.set(id, height);
    if (delta === 0 || CSS.supports("overflow-anchor", "auto")) return;

    // At the end of the scroll range, the browser has already clamped the
    // position by the amount the content shrank.
    const atEnd = root.scrollTop >= root.scrollHeight - root.clientHeight - 1;
    if (delta < 0 && atEnd) return;

    const previousBottom = row.getBoundingClientRect().bottom - delta;
    if (previousBottom <= root.getBoundingClientRect().top) {
      root.scrollTop += delta;
    }
  });

  return (
    <div
      ref={rowRef}
      id={id}
      className={className}
      style={
        mounted
          ? undefined
          : { height: heightCache.get(id) ?? ESTIMATED_ROW_HEIGHT_PX }
      }
      onFocus={() => {
        hasFocusRef.current = true;
      }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) {
          hasFocusRef.current = false;
          // The row may have left the margin while it held focus.
          if (!isIntersectingRef.current) setNearViewport(false);
        }
      }}
    >
      {mounted ? children : null}
    </div>
  );
}
