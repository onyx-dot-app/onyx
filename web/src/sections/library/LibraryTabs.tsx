"use client";

import { useCallback, useEffect, useRef } from "react";
import type { Route } from "next";
import { useTranslations } from "next-intl";
import { useDirection } from "@radix-ui/react-direction";
import { Button, Text } from "@opal/components";
import { SvgHome, SvgX } from "@opal/icons";
import {
  scrollEdgeFadeClass,
  useRovingTabKeys,
  useScrollEdges,
} from "@opal/hooks";
import { Section } from "@opal/layouts";
import { isAppRoute, NavLink, useNavigation } from "@opal/navigation";
import { cn } from "@opal/utils";
import useScreenSize from "@/hooks/useScreenSize";
import { isLibraryItemGone } from "@/lib/library/constants";
import { useLibraryFile } from "@/lib/library/hooks";
import { LIBRARY_PATH } from "@/lib/library/paths";
import { useLibraryTabs } from "@/lib/library/tabsHooks";
import type { LibraryFileTab } from "@/lib/library/tabs";
import { getFileIcon } from "@/lib/utils";
import { LibraryTabActionsSlot } from "@/sections/library/LibraryTabActions";

const TAB_CLASS =
  "group/tab relative shrink-0 rounded-t-08 border-x border-t transition-colors";
const ACTIVE_CLASS =
  "z-10 border-border-01 bg-background-neutral-00 text-text-05";
const INACTIVE_CLASS =
  "border-transparent text-text-03 hover:bg-background-tint-02";

/** A stored tab URL, or the Library home when it is not an app page. */
function asRoute(url: string): Route {
  return isAppRoute(url) ? url : LIBRARY_PATH;
}

interface TabLinkProps {
  href: string;
  active: boolean;
  label: string;
  icon: React.ReactNode;
  closeLabel?: string;
  compact: boolean;
  onClose?: () => void;
  register: (element: HTMLAnchorElement | null) => void;
}

function TabLink({
  href,
  active,
  label,
  icon,
  closeLabel,
  compact,
  onClose,
  register,
}: TabLinkProps) {
  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      gap={0.5}
      width="fit"
      height="auto"
      className={cn(TAB_CLASS, active ? ACTIVE_CLASS : INACTIVE_CLASS)}
    >
      <NavLink
        href={asRoute(href)}
        ref={register}
        role="tab"
        aria-selected={active}
        tabIndex={active ? 0 : -1}
        title={label}
        data-library-tab
        className={cn(
          "min-w-0 rounded-t-08 py-2 ps-3 outline-none focus-visible:ring-2 focus-visible:ring-border-04",
          onClose ? "pe-1" : "pe-3",
          compact ? "max-w-[9rem]" : "max-w-[15rem]"
        )}
        onAuxClick={(event) => {
          if (event.button !== 1 || !onClose) return;
          event.preventDefault();
          onClose();
        }}
        onMouseDown={(event) => {
          // Middle-click closes; stop the browser's own new-tab open.
          if (event.button === 1 && onClose) event.preventDefault();
        }}
      >
        <Section
          flexDirection="row"
          justifyContent="start"
          gap={1.5}
          width="full"
          height="auto"
        >
          {icon}
          <Text
            font="main-ui-body"
            color={active ? "text-05" : "text-03"}
            maxLines={1}
          >
            {label}
          </Text>
        </Section>
      </NavLink>
      {onClose && (
        <div className="pe-1.5">
          <Button
            icon={SvgX}
            prominence="tertiary"
            size="2xs"
            aria-label={closeLabel}
            tooltip={closeLabel}
            tabIndex={-1}
            onClick={onClose}
          />
        </div>
      )}
    </Section>
  );
}

interface FileTabProps {
  tab: LibraryFileTab;
  active: boolean;
  compact: boolean;
  onClose: (id: string) => void;
  onName: (id: string, name: string) => void;
  register: (id: string, element: HTMLAnchorElement | null) => void;
}

function FileTab({
  tab,
  active,
  compact,
  onClose,
  onName,
  register,
}: FileTabProps) {
  const t = useTranslations("library.tabs");
  // A read records no view, so a restored tab does not touch Recent. Each
  // tab reads its file, so a focus does not read them all again: a Library
  // change revalidates them.
  const { data, error } = useLibraryFile(tab.id, { revalidateOnFocus: false });
  const liveName = data?.name;
  useEffect(() => {
    if (liveName) onName(tab.id, liveName);
  }, [liveName, onName, tab.id]);
  const gone = isLibraryItemGone(error);
  // A file that is gone closes its tab, unless the user is looking at it.
  useEffect(() => {
    if (gone && !active) onClose(tab.id);
  }, [gone, active, onClose, tab.id]);
  const name = gone ? t("notFound") : (liveName ?? tab.name ?? t("untitled"));
  const Icon = getFileIcon(name);
  return (
    <TabLink
      href={tab.url}
      active={active}
      label={name}
      compact={compact}
      icon={<Icon size={16} className="shrink-0 text-text-03" />}
      closeLabel={t("close", { name })}
      onClose={() => onClose(tab.id)}
      register={(element) => register(tab.id, element)}
    />
  );
}

const HOME_KEY = "library";

/** The strip of open Library files, above every Library page, with the open
 * file's actions at its end. */
export default function LibraryTabs() {
  const t = useTranslations("library.tabs");
  const navigation = useNavigation();
  const { isMobile } = useScreenSize();
  const { state, activeId, libraryUrl, close, rename } = useLibraryTabs();
  const scroller = useRef<HTMLDivElement>(null);
  const links = useRef(new Map<string, HTMLAnchorElement>());
  const { targetOf } = useRovingTabKeys({ direction: useDirection() });
  const { edges, update, reveal } = useScrollEdges(scroller);

  const register = useCallback(
    (id: string, element: HTMLAnchorElement | null) => {
      if (element) links.current.set(id, element);
      else links.current.delete(id);
    },
    []
  );

  const closeTab = useCallback(
    (id: string) => {
      const next = close(id);
      if (next !== null) navigation.go(asRoute(next));
    },
    [close, navigation]
  );

  const activeKey = activeId ?? HOME_KEY;
  useEffect(() => {
    // The link's parent is the whole tab, with its close button.
    const revealActive = () =>
      reveal(links.current.get(activeKey)?.parentElement);
    revealActive();
    const element = scroller.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    // The file's actions narrow the strip when its file loads.
    const observer = new ResizeObserver(revealActive);
    observer.observe(element);
    return () => observer.disconnect();
  }, [activeKey, state.tabs.length, reveal]);

  const order = [HOME_KEY, ...state.tabs.map((tab) => tab.id)];

  function onKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    const focused = order.findIndex(
      (key) => links.current.get(key) === document.activeElement
    );
    if (focused < 0) return;
    const key = order[focused];
    if (
      (event.key === "Delete" || event.key === "Backspace") &&
      key !== undefined &&
      key !== HOME_KEY
    ) {
      event.preventDefault();
      const neighbor = order[focused + 1] ?? order[focused - 1];
      closeTab(key);
      if (neighbor) links.current.get(neighbor)?.focus();
      return;
    }
    const target = targetOf(event.key, focused, order.length);
    if (target === null) return;
    event.preventDefault();
    links.current.get(order[target] ?? "")?.focus();
  }

  return (
    // The strip takes the tabs' height, and its bottom line draws over them, so
    // every tab sits on the line.
    <div className="sticky top-0 z-30 shrink-0 bg-background-tint-00 px-2 pt-1.5 after:pointer-events-none after:absolute after:inset-x-0 after:bottom-0 after:z-20 after:h-px after:bg-border-01">
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="end"
        gap={2}
        height="auto"
      >
        <Section
          ref={scroller}
          role="tablist"
          aria-label={t("label")}
          flexDirection="row"
          justifyContent="start"
          alignItems="end"
          gap={0.5}
          grow={1}
          height="auto"
          onKeyDown={onKeyDown}
          onScroll={update}
          className={cn(
            "min-w-0 overflow-x-auto overflow-y-hidden [scrollbar-width:none]",
            scrollEdgeFadeClass(edges)
          )}
        >
          <TabLink
            href={libraryUrl}
            active={activeId === null}
            label={t("library")}
            compact={isMobile}
            icon={<SvgHome size={16} className="shrink-0 text-text-03" />}
            register={(element) => register(HOME_KEY, element)}
          />
          {state.tabs.map((tab) => (
            <FileTab
              key={tab.id}
              tab={tab}
              active={tab.id === activeId}
              compact={isMobile}
              onClose={closeTab}
              onName={rename}
              register={register}
            />
          ))}
        </Section>
        <LibraryTabActionsSlot />
      </Section>
    </div>
  );
}
