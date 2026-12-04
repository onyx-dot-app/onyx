"use client";

import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type SyntheticEvent,
} from "react";
import { useDirection } from "@radix-ui/react-direction";
import { useReducedMotion } from "motion/react";
import {
  DndContext,
  MouseSensor,
  TouchSensor,
  closestCenter,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import {
  SortableContext,
  horizontalListSortingStrategy,
  useSortable,
} from "@dnd-kit/sortable";
import {
  restrictToHorizontalAxis,
  restrictToFirstScrollableAncestor,
} from "@dnd-kit/modifiers";
import { CSS } from "@dnd-kit/utilities";
import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  TextButton,
  type DropdownMenuItem,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import { Section } from "@opal/layouts";
import { SvgPlus, SvgX } from "@opal/icons";
import type { IconFunctionComponent, RichNodes } from "@opal/types";
import { cn } from "@opal/utils";

export function panelTabDomId(id: string): string {
  return `output-panel-tab-${encodeURIComponent(id)}`;
}
export function panelContentDomId(id: string): string {
  return `output-panel-content-${encodeURIComponent(id)}`;
}

/** One tab of an output panel's tab strip. */
export interface PanelTabItem {
  id: string;
  // The tab's name, also for assistive technology
  label: string;
  // Shown in place of `label` when parts of it need their own direction
  content?: RichNodes;
  icon: IconFunctionComponent;
  // Moves by drag or Alt+arrow, only to the place of another movable tab
  movable: boolean;
}

interface PanelTabStripProps {
  tabs: PanelTabItem[];
  activeTabId: string | null;
  onSelect: (id: string) => void;
  onClose: (id: string) => void;
  // Moves a movable tab to the index of another movable tab, by drag or
  // Alt+arrow
  onReorder: (id: string, index: number) => void;
  // The "+" menu that opens more tabs
  menuItems?: DropdownMenuItem[];
  // A change closes the "+" menu
  menuResetKey?: string;
  disabled?: boolean;
}
interface SortableTabProps {
  id: string;
  active: boolean;
  disabled: boolean;
  movable: boolean;
  register: (element: HTMLDivElement | null) => void;
  onSelect: () => void;
  children: ReactNode;
}

function SortableTab({
  id,
  active,
  disabled,
  movable,
  register,
  onSelect,
  children,
}: SortableTabProps) {
  const reducedMotion = useReducedMotion();
  const direction = useDirection();
  // The close button takes presses without starting a drag
  const onCloseButton = (event: SyntheticEvent) =>
    event.target instanceof Element &&
    event.target.closest("[data-tab-close]") !== null;
  const { setNodeRef, listeners, transform, transition, isDragging } =
    useSortable({
      id,
      // A boolean only stops dragging; fixed tabs must not take drops either
      disabled: { draggable: disabled || !movable, droppable: !movable },
      transition: reducedMotion ? null : { duration: 180, easing: "ease-out" },
      // Closing a tab shifts its neighbors immediately; only dragging animates them.
      animateLayoutChanges: ({ isSorting }) => isSorting,
    });
  return (
    <Hoverable.Root group="resource-tab" width="fit">
      <div
        role="presentation"
        dir={direction}
        ref={(element) => {
          setNodeRef(element);
          register(element);
        }}
        className={cn(
          // The height of the URL bar's md controls under the strip (28px);
          // the icon sits 6px in, as in an md button
          "group relative h-7 max-w-[180px] touch-pan-x select-none rounded-08 px-1",
          active ? "bg-background-neutral-02" : "bg-background-neutral-01",
          isDragging && "z-10 shadow-md"
        )}
        style={{ transform: CSS.Translate.toString(transform), transition }}
        onClick={() => {
          if (!disabled) onSelect();
        }}
        onMouseDown={(event) => {
          if (event.button === 0 && !onCloseButton(event))
            listeners?.onMouseDown?.(event);
        }}
        onTouchStart={(event) => {
          if (!onCloseButton(event)) listeners?.onTouchStart?.(event);
        }}
      >
        {/* Section takes no style, and the sortable node needs its transform */}
        <Section flexDirection="row" justifyContent="start" gap={1}>
          {children}
        </Section>
      </div>
    </Hoverable.Root>
  );
}

/**
 * The tab strip of an output panel such as the chat's right panel. Tabs can close and reorder, and a "+" menu can open more.
 */
export function PanelTabStrip({
  tabs,
  activeTabId,
  onSelect,
  onClose,
  onReorder,
  menuItems,
  menuResetKey,
  disabled = false,
}: PanelTabStripProps) {
  const t = useTranslations("outputPanel.tabStrip");
  const direction = useDirection();
  const sortableIds = tabs.map((tab) => tab.id);
  // The horizontal strategy expects physical left-to-right order.
  if (direction === "rtl") sortableIds.reverse();
  const strip = useRef<HTMLDivElement>(null);
  const plus = useRef<HTMLElement>(null);
  const nodes = useRef(new Map<string, HTMLDivElement>());
  const suppressClick = useRef(false);
  const closedTab = useRef<string | null>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- moves DOM focus to the next tab or the plus button after a tab closes
  useLayoutEffect(() => {
    if (!closedTab.current || tabs.some((tab) => tab.id === closedTab.current))
      return;
    closedTab.current = null;
    if (activeTabId)
      nodes.current
        .get(activeTabId)
        ?.querySelector<HTMLElement>('[role="tab"]')
        ?.focus();
    else plus.current?.focus();
  }, [tabs, activeTabId]);
  // A touch swipe scrolls the strip; a press and hold starts a drag
  const sensors = useSensors(
    useSensor(MouseSensor, { activationConstraint: { distance: 6 } }),
    useSensor(TouchSensor, {
      activationConstraint: { delay: 250, tolerance: 6 },
    })
  );
  const [menu, setMenu] = useState({ mode: menuResetKey, open: false });
  if (menu.mode !== menuResetKey) setMenu({ mode: menuResetKey, open: false });
  const [edges, setEdges] = useState({ start: false, end: false });
  const [announcement, setAnnouncement] = useState("");

  function updateEdges() {
    const element = strip.current;
    if (!element) return;
    const left = element.scrollLeft > 1;
    const right =
      element.scrollLeft + element.clientWidth < element.scrollWidth - 1;
    setEdges(
      direction === "rtl"
        ? { start: right, end: left }
        : { start: left, end: right }
    );
  }
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- ResizeObserver that updates the tab strip edge fades
  useEffect(() => {
    const element = strip.current;
    if (!element) return;
    const observer = new ResizeObserver(updateEdges);
    observer.observe(element);
    if (element.firstElementChild) observer.observe(element.firstElementChild);
    // An RTL row starts at the scroller's right end
    if (direction === "rtl") element.scrollLeft = element.scrollWidth;
    updateEdges();
    return () => observer.disconnect();
  }, [direction]);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- scrolls the tab strip DOM so the active tab is visible
  useEffect(() => {
    const element = nodes.current.get(activeTabId ?? "");
    const scroller = strip.current;
    if (!element || !scroller) return;
    const bounds = scroller.getBoundingClientRect();
    const tabBounds = element.getBoundingClientRect();
    if (tabBounds.left < bounds.left)
      scroller.scrollLeft += tabBounds.left - bounds.left;
    else if (tabBounds.right > bounds.right)
      scroller.scrollLeft += tabBounds.right - bounds.right;
    updateEdges();
  }, [activeTabId, direction]);
  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCenter}
      modifiers={[restrictToHorizontalAxis, restrictToFirstScrollableAncestor]}
      autoScroll={{ canScroll: (element) => element === strip.current }}
      accessibility={{
        screenReaderInstructions: { draggable: "" },
        announcements: {
          onDragStart: () => undefined,
          onDragOver: () => undefined,
          onDragEnd: () => undefined,
          onDragCancel: () => undefined,
        },
      }}
      onDragStart={() => {
        suppressClick.current = true;
      }}
      onDragEnd={({ active, over }) => {
        // Fixed tabs take no drops, so `over` is a movable tab or none
        const index = tabs.findIndex((tab) => tab.id === over?.id);
        if (index < 0 || active.id === over?.id) return;
        onReorder(String(active.id), index);
        setAnnouncement(
          t("reordered.label", { position: index + 1, count: tabs.length })
        );
      }}
    >
      <Section
        flexDirection="row"
        justifyContent="start"
        height="auto"
        gap={1}
        className="min-w-0 flex-1"
        onPointerDownCapture={() => {
          suppressClick.current = false;
        }}
        onClickCapture={(event) => {
          if (!suppressClick.current || event.detail === 0) return;
          event.preventDefault();
          event.stopPropagation();
        }}
      >
        <div className="relative min-w-0">
          {/* Keep scrollLeft nonnegative for dnd-kit; the inner row preserves UI direction. */}
          <div
            ref={strip}
            dir="ltr"
            role="tablist"
            aria-label={t("list.label")}
            className="min-w-0 overflow-x-auto overscroll-contain [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
            onScroll={updateEdges}
            onWheel={(event) => {
              if (
                Math.abs(event.deltaY) > Math.abs(event.deltaX) &&
                strip.current &&
                strip.current.scrollWidth > strip.current.clientWidth
              ) {
                event.preventDefault();
                strip.current.scrollLeft +=
                  event.deltaY * (direction === "rtl" ? -1 : 1);
              }
            }}
          >
            {/* Tabs fit their labels; the strip scrolls when they overflow.
                The row grows with its tabs: a full-width row would overflow
                at its left in RTL, which the LTR scroller cannot reach. */}
            <Section
              dir={direction}
              flexDirection="row"
              justifyContent="start"
              width="fit"
              height="auto"
              gap={1}
              className="min-w-full [&>*]:shrink-0"
            >
              <SortableContext
                items={sortableIds}
                strategy={horizontalListSortingStrategy}
              >
                {tabs.map((tab, index) => {
                  const id = tab.id;
                  const active = id === activeTabId;
                  const Icon = tab.icon;
                  const iconTile = (
                    <Section
                      width={1.25}
                      height={1.25}
                      gap={0}
                      className="text-text-03"
                      aria-hidden
                    >
                      {/* A button's icon size */}
                      <Icon className="size-4" />
                    </Section>
                  );
                  return (
                    <SortableTab
                      key={id}
                      id={id}
                      active={active}
                      disabled={disabled}
                      movable={tab.movable}
                      onSelect={() => onSelect(id)}
                      register={(element) => {
                        if (element) nodes.current.set(id, element);
                        else nodes.current.delete(id);
                      }}
                    >
                      {/* Not a sized Section: its overflow would clip the
                          close button's focus ring */}
                      <div className="size-5 shrink-0">
                        <Section gap={0}>
                          <Hoverable.Item
                            group="resource-tab"
                            variant="replace-on-hover"
                            resting={iconTile}
                          >
                            <Button
                              data-tab-close
                              disabled={disabled}
                              icon={SvgX}
                              size="2xs"
                              prominence="tertiary"
                              aria-label={t("close.label", {
                                name: tab.label,
                              })}
                              onClick={(event) => {
                                event.stopPropagation();
                                closedTab.current = id;
                                onClose(id);
                              }}
                            />
                          </Hoverable.Item>
                        </Section>
                      </div>
                      <div className="min-w-0 overflow-hidden pe-2 [&_p]:truncate">
                        <TextButton
                          passive
                          disabled={disabled}
                          role="tab"
                          id={panelTabDomId(id)}
                          aria-controls={panelContentDomId(id)}
                          aria-selected={active}
                          aria-label={tab.label}
                          // Labels can be names that the model or sandbox chose
                          dir="auto"
                          tabIndex={
                            active || (!activeTabId && index === 0) ? 0 : -1
                          }
                          font="main-ui-body"
                          onKeyDown={(event) => {
                            if (disabled) return;
                            if (event.key === "Enter" || event.key === " ") {
                              event.preventDefault();
                              onSelect(id);
                              return;
                            }
                            const rtl = direction === "rtl";
                            const delta =
                              event.key === "ArrowLeft"
                                ? rtl
                                  ? 1
                                  : -1
                                : event.key === "ArrowRight"
                                  ? rtl
                                    ? -1
                                    : 1
                                  : 0;
                            if (event.altKey && delta) {
                              event.preventDefault();
                              // A move passes fixed tabs to the next movable
                              // tab, as a drop on it does
                              let destination = index + delta;
                              while (tabs[destination]?.movable === false)
                                destination += delta;
                              if (!tab.movable || !tabs[destination]) return;
                              onReorder(id, destination);
                              setAnnouncement(
                                t("reordered.label", {
                                  position: destination + 1,
                                  count: tabs.length,
                                })
                              );
                              return;
                            }
                            const destination =
                              event.key === "Home"
                                ? 0
                                : event.key === "End"
                                  ? tabs.length - 1
                                  : delta
                                    ? (index + delta + tabs.length) %
                                      tabs.length
                                    : -1;
                            const next = tabs[destination];
                            if (next) {
                              event.preventDefault();
                              onSelect(next.id);
                              nodes.current
                                .get(next.id)
                                ?.querySelector<HTMLElement>('[role="tab"]')
                                ?.focus();
                            }
                          }}
                        >
                          {tab.content ?? tab.label}
                        </TextButton>
                      </div>
                    </SortableTab>
                  );
                })}
              </SortableContext>
            </Section>
          </div>
          {edges.start && (
            <div
              aria-hidden
              className="pointer-events-none absolute inset-y-0 start-0 w-5 bg-gradient-to-r from-background-neutral-01 to-transparent rtl:bg-gradient-to-l"
            />
          )}
          {edges.end && (
            <div
              aria-hidden
              className="pointer-events-none absolute inset-y-0 end-0 w-5 bg-gradient-to-l from-background-neutral-01 to-transparent rtl:bg-gradient-to-r"
            />
          )}
        </div>
        {menuItems && (
          <Dropdown
            open={menu.open}
            onOpenChange={(open) => setMenu({ mode: menuResetKey, open })}
            width={40}
            disabled={disabled}
          >
            <Dropdown.Trigger asChild>
              <Button
                ref={plus}
                icon={SvgPlus}
                size="sm"
                prominence="tertiary"
                aria-label={t("open.label")}
              />
            </Dropdown.Trigger>
            <Dropdown.Data
              sizePreset="secondary"
              label={t("open.label")}
              items={menuItems}
            />
          </Dropdown>
        )}
        <div className="sr-only" role="status" aria-live="polite">
          {announcement}
        </div>
      </Section>
    </DndContext>
  );
}
