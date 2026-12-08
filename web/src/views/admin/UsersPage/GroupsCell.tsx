"use client";

import { useState, useRef, useLayoutEffect, useCallback } from "react";
import { useResizeObserver } from "@opal/hooks";
import { useTranslations } from "next-intl";
import { Hoverable } from "@opal/core";
import { clickOnKeyDown } from "@opal/utils";
import { SvgEdit } from "@opal/icons";
import { Button, Badge, Text, useCreateModal } from "@opal/components";
import { Tooltip } from "@opal/components";
import EditUserModal from "./EditUserModal";
import { useCanManageGroups } from "@/lib/permissions/hooks";
import type { UserRow, UserGroupInfo } from "./types";

interface GroupsCellProps {
  groups: UserGroupInfo[];
  user: UserRow;
  onMutate: () => void;
}

/**
 * Measures how many Badge pills fit in the container, accounting for a "+N"
 * overflow counter when not all tags are visible. Uses a two-phase render:
 * first renders all tags (clipped by overflow:hidden) for measurement, then
 * re-renders with only the visible subset + "+N".
 *
 * Hovering the cell shows a tooltip with ALL groups. Clicking opens the
 * edit groups modal.
 */
export default function GroupsCell({
  groups,
  user,
  onMutate,
}: GroupsCellProps) {
  const t = useTranslations("admin.users");
  const editModal = useCreateModal();
  const [visibleCount, setVisibleCount] = useState<number | null>(null);
  // below Business the editor is empty, so show pills but don't open it
  const canManageGroups = useCanManageGroups();
  const editable = Boolean(user.id) && canManageGroups;
  // The ref serves the measurement, which runs before the state commits; the
  // state serves the observer, as the container element swaps when the list
  // empties.
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const attachContainer = useCallback((node: HTMLDivElement | null) => {
    containerRef.current = node;
    setContainer(node);
  }, []);

  const computeVisibleCount = useCallback(() => {
    const container = containerRef.current;
    if (!container || groups.length <= 1) {
      setVisibleCount(groups.length);
      return;
    }

    const tags = container.querySelectorAll<HTMLElement>("[data-group-tag]");
    if (tags.length === 0) return;

    const containerWidth = container.clientWidth;
    const gap = 4; // gap-1
    const counterWidth = 32; // "+N" Badge approximate width

    let used = 0;
    let count = 0;

    for (let i = 0; i < tags.length; i++) {
      const tagWidth = tags[i]!.offsetWidth;
      const gapBefore = count > 0 ? gap : 0;
      const hasMore = i < tags.length - 1;
      const reserve = hasMore ? gap + counterWidth : 0;

      if (used + gapBefore + tagWidth + reserve <= containerWidth) {
        used += gapBefore + tagWidth;
        count++;
      } else {
        break;
      }
    }

    setVisibleCount(Math.max(1, count));
  }, [groups]);

  // Reset to measurement phase when groups change
  const [measuredGroups, setMeasuredGroups] = useState(groups);
  if (measuredGroups !== groups) {
    setMeasuredGroups(groups);
    setVisibleCount(null);
  }

  // Measure after the "show all" render
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- measures the rendered tags in the DOM before paint to count how many fit
  useLayoutEffect(() => {
    if (visibleCount !== null) return;
    computeVisibleCount();
  }, [visibleCount, computeVisibleCount]);

  // Re-measure when the container width changes (e.g. window resize).
  // Track width so height-only changes (from the measurement cycle toggling
  // visible tags) don't cause an infinite render loop.
  const lastWidthRef = useRef(0);

  useResizeObserver(container, (entry) => {
    const width = entry.contentRect.width;
    if (Math.abs(width - lastWidthRef.current) < 1) return;
    lastWidthRef.current = width;
    setVisibleCount(null);
  });

  const isMeasuring = visibleCount === null;
  const effectiveVisible = visibleCount ?? groups.length;
  const overflowCount = groups.length - effectiveVisible;
  const hasOverflow = !isMeasuring && overflowCount > 0;

  const allGroupsTooltip = (
    <div className="flex flex-wrap gap-1 max-w-56">
      {groups.map((g) => (
        <div key={g.id} className="max-w-40">
          <Badge title={g.name} size={6} />
        </div>
      ))}
    </div>
  );

  const tagsContent = (
    <>
      {(isMeasuring ? groups : groups.slice(0, effectiveVisible)).map((g) => (
        <div key={g.id} data-group-tag className="shrink-0">
          <Badge title={g.name} size={6} />
        </div>
      ))}
      {hasOverflow && (
        <div className="shrink-0">
          <Badge
            title={t("groupsCell.overflow.label", { count: overflowCount })}
            size={6}
          />
        </div>
      )}
    </>
  );

  return (
    <>
      <Hoverable.Root group="tags">
        {/* The cell holds its own edit button, so it stays a div with button
        semantics rather than a <button> wrapping a <button>. */}
        <div
          className={`relative flex justify-between items-center w-full min-w-0 ${
            editable ? "cursor-pointer" : ""
          }`}
          {...(editable
            ? {
                role: "button" as const,
                tabIndex: 0,
                "aria-label": t("groupsCell.editCell.ariaLabel"),
                onClick: () => editModal.toggle(true),
                onKeyDown: clickOnKeyDown(() => editModal.toggle(true)),
              }
            : {})}
        >
          {groups.length === 0 ? (
            <div
              ref={attachContainer}
              className="flex items-center gap-1 overflow-hidden flex-nowrap min-w-0 -me-7"
            >
              <Text as="span" font="secondary-body" color="text-03">
                —
              </Text>
            </div>
          ) : (
            /* Suppressed, not dropped: dropping the tooltip remounts the row,
            which re-attaches the ref the overflow measurement reads. */
            <Tooltip
              side="bottom"
              align="start"
              tooltip={allGroupsTooltip}
              suppressed={!hasOverflow}
              delayDuration={200}
            >
              <div
                ref={attachContainer}
                className="flex items-center gap-1 overflow-hidden flex-nowrap min-w-0 -me-7"
              >
                {tagsContent}
              </div>
            </Tooltip>
          )}
          {editable && (
            <Hoverable.Item group="tags" variant="appear-on-hover">
              <Button
                icon={SvgEdit}
                prominence="tertiary"
                tooltip={t("groupsCell.editButton.tooltip")}
                tooltipSide="start"
                onClick={(e) => {
                  e.stopPropagation();
                  editModal.toggle(true);
                }}
              />
            </Hoverable.Item>
          )}
        </div>
      </Hoverable.Root>
      <editModal.Provider>
        {user.id != null && (
          <EditUserModal
            user={{ ...user, id: user.id }}
            onClose={() => editModal.toggle(false)}
            onMutate={onMutate}
          />
        )}
      </editModal.Provider>
    </>
  );
}
