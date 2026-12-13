"use client";

import {
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { useTranslations } from "next-intl";
import { LineItemButton, Popover, Text } from "@opal/components";
import {
  flattenSections,
  pickerEntryKey,
  type PickerEntry,
  type PickerSections,
} from "@/lib/skills/picker";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import { useLibraryCardMeta } from "@/sections/library/LibraryCards";
import { libraryFileKind } from "@/lib/library/fileKind";
import { SvgFileText, SvgSettings } from "@opal/icons";
import type { IconFunctionComponent, RichStr } from "@opal/types";

interface EntryPickerPopoverProps {
  open: boolean;
  anchorRect: DOMRect | null;
  /** The typed query; a change highlights the first row again. */
  query: string;
  /** The entries to show, already filtered by the caller; never empty while
   * open. */
  sections: PickerSections;
  onSelect: (entry: PickerEntry) => void;
  /** Esc: hides the picker until its trigger is deleted. */
  onEscape: () => void;
  /** Any other close, such as a pointer down outside the menu, including in
   * the input: ends the session without hiding the word. */
  onDismiss: () => void;
  /** The character that opened the picker; rows show it before the name. */
  trigger: string;
  /** A last row that opens the page where the user manages skills. */
  onManageSkills?: () => void;
}

function EntryPickerPopover({
  open,
  anchorRect,
  query,
  sections,
  onSelect,
  onEscape,
  onDismiss,
  trigger,
  onManageSkills,
}: EntryPickerPopoverProps) {
  const t = useTranslations("chat.input");
  const fileMeta = useLibraryCardMeta();
  const [selectedIndex, setSelectedIndex] = useState(0);
  const scrollContainerRef = useRef<HTMLDivElement>(null);

  const flatEntries = useMemo(() => flattenSections(sections), [sections]);

  useEffect(() => {
    setSelectedIndex(0);
  }, [open, query]);

  // SWR may revalidate while open and shrink the row count; clamp so Enter
  // doesn't silently fall back to a different row than the one highlighted.
  // The Manage skills footer takes the index after the last entry.
  const rowCount = flatEntries.length + (onManageSkills ? 1 : 0);
  const footerIndex = onManageSkills ? flatEntries.length : null;

  useEffect(() => {
    setSelectedIndex((i) => (rowCount === 0 ? 0 : Math.min(i, rowCount - 1)));
  }, [rowCount]);

  useEffect(() => {
    if (!open) return;
    const container = scrollContainerRef.current;
    if (!container) return;
    const row = container.querySelector<HTMLElement>(
      `[data-row-index="${selectedIndex}"]`
    );
    row?.scrollIntoView({ block: "nearest" });
  }, [open, selectedIndex]);

  useEffect(() => {
    if (!open) return;

    function handleKeyDown(e: KeyboardEvent) {
      if (e.isComposing) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        e.stopPropagation();
        setSelectedIndex((i) => (i + 1) % rowCount);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        e.stopPropagation();
        setSelectedIndex((i) => (i - 1 + rowCount) % rowCount);
      } else if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        e.stopPropagation();
        if (selectedIndex === footerIndex && onManageSkills) {
          onDismiss();
          onManageSkills();
          return;
        }
        const entry = flatEntries[selectedIndex] ?? flatEntries[0];
        if (entry) onSelect(entry);
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onEscape();
      }
    }

    document.addEventListener("keydown", handleKeyDown, true);
    return () => document.removeEventListener("keydown", handleKeyDown, true);
  }, [
    open,
    flatEntries,
    rowCount,
    footerIndex,
    selectedIndex,
    onSelect,
    onEscape,
    onDismiss,
    onManageSkills,
  ]);

  if (!anchorRect) return null;

  // `position: fixed` is containing-block-relative under a transformed
  // ancestor (some app shells), so portal to body to
  // keep the anchor's coords viewport-relative.
  if (typeof document === "undefined") return null;

  return createPortal(
    <Popover
      open={open}
      onOpenChange={(next) => {
        if (!next) onDismiss();
      }}
    >
      <Popover.Anchor asChild>
        <div
          aria-hidden
          style={{
            position: "fixed",
            left: anchorRect.left,
            top: anchorRect.top,
            width: 0,
            height: anchorRect.height || 1,
            pointerEvents: "none",
          }}
        />
      </Popover.Anchor>
      <Popover.Content
        side="top"
        align="start"
        width={70}
        onOpenAutoFocus={(e) => e.preventDefault()}
        onEscapeKeyDown={(e) => e.preventDefault()}
        data-testid="skill-picker-popover"
        aria-label={t("entryPickerPopover.content.ariaLabel")}
      >
        <Popover.Menu
          scrollContainerRef={scrollContainerRef}
          footer={
            onManageSkills ? (
              <LineItemButton
                icon={SvgSettings}
                title={t("entryPickerPopover.manageSkills.label")}
                state={selectedIndex === footerIndex ? "selected" : "empty"}
                selectVariant="select-heavy"
                data-row-index={footerIndex ?? undefined}
                onMouseEnter={() => {
                  if (footerIndex !== null) setSelectedIndex(footerIndex);
                }}
                onMouseDown={(event) => {
                  event.preventDefault();
                  onDismiss();
                  onManageSkills();
                }}
              />
            ) : undefined
          }
        >
          {buildMenuChildren({
            sections,
            selectedIndex,
            onSelect,
            onHover: setSelectedIndex,
            trigger,
            fileMeta,
            groupLabels: {
              skills: t("entryPickerPopover.skillsGroup.label"),
              integrations: t("entryPickerPopover.integrationsGroup.label"),
              files: t("entryPickerPopover.filesGroup.label"),
            },
          })}
        </Popover.Menu>
      </Popover.Content>
    </Popover>,
    document.body
  );
}

interface BuildMenuChildrenArgs {
  sections: PickerSections;
  selectedIndex: number;
  onSelect: (entry: PickerEntry) => void;
  onHover: (idx: number) => void;
  trigger: string;
  /** "Doc · 3 hours ago", under a file's name. */
  fileMeta: ReturnType<typeof useLibraryCardMeta>;
  /** Translated copy: this helper is not a component, so it cannot call `t`. */
  groupLabels: { skills: string; integrations: string; files: string };
}

function buildMenuChildren({
  sections,
  selectedIndex,
  onSelect,
  onHover,
  trigger,
  fileMeta,
  groupLabels,
}: BuildMenuChildrenArgs): ReactNode[] {
  // Groups must stay in `flattenSections` order — keyboard nav indexes into that
  // flat list, so a running index is what keeps the two aligned.
  const groups: { key: string; label: string; entries: PickerEntry[] }[] = [
    { key: "skills", label: groupLabels.skills, entries: sections.skills },
    {
      key: "integrations",
      label: groupLabels.integrations,
      entries: sections.integrations,
    },
    { key: "files", label: groupLabels.files, entries: sections.files ?? [] },
  ];

  const children: ReactNode[] = [];
  let idx = 0;

  for (const group of groups) {
    if (group.entries.length === 0) continue;
    if (children.length > 0) children.push(null);
    children.push(
      <SectionHeader key={`${group.key}-header`} label={group.label} />
    );
    for (const entry of group.entries) {
      const rowProps = {
        selected: idx === selectedIndex,
        onHover: () => onHover(idx),
        onPick: () => onSelect(entry),
        rowIndex: idx,
      };
      children.push(
        entry.kind === "skill" ? (
          <EntryRow
            key={pickerEntryKey(entry)}
            {...rowProps}
            title={`${trigger}${entry.name}`}
            description={entry.description}
            source={entry.source ?? null}
            testId={`skill-picker-row-${entry.name}`}
          />
        ) : entry.kind === "integration" ? (
          <EntryRow
            key={pickerEntryKey(entry)}
            {...rowProps}
            icon={integrationLogo(entry.integration)}
            title={`${trigger}${entry.integration.name}`}
            description={entry.integration.description}
            testId={`integration-picker-row-${entry.integration.id}`}
          />
        ) : (
          <EntryRow
            key={pickerEntryKey(entry)}
            {...rowProps}
            icon={SvgFileText}
            title={entry.file.name}
            description={fileMeta(
              libraryFileKind(entry.file.name),
              entry.file.updated_at
            )}
            testId={`file-picker-row-${entry.file.id}`}
            ripple
          />
        )
      );
      idx += 1;
    }
  }

  return children;
}

function SectionHeader({ label }: { label: string | RichStr }) {
  return (
    <div className="px-2 pt-1 pb-0.5">
      <Text font="secondary-action" color="text-03">
        {label}
      </Text>
    </div>
  );
}

// Long enough to see the ripple start, short enough that the pick feels
// immediate.
const ENTRY_RIPPLE_PICK_MS = 160;

interface EntryRowProps {
  title: string | RichStr;
  description: string | RichStr | null;
  /** An integration's logo; a skill row has none. */
  icon?: IconFunctionComponent;
  /** A skill's source display name, shown at the row's end. */
  source?: string | RichStr | null;
  /** A press ripples out from the pointer before the pick, as ChatGPT's
   * `@` menu does. */
  ripple?: boolean;
  testId: string;
  selected: boolean;
  onHover: () => void;
  onPick: () => void;
  rowIndex: number;
}

function EntryRow({
  title,
  description,
  icon,
  source,
  ripple,
  testId,
  selected,
  onHover,
  onPick,
  rowIndex,
}: EntryRowProps) {
  // Where the press landed, in the row; a new key restarts the animation.
  const [press, setPress] = useState<{
    x: number;
    y: number;
    key: number;
  } | null>(null);
  const pick = (event: MouseEvent<HTMLElement>) => {
    event.preventDefault();
    if (!ripple) {
      onPick();
      return;
    }
    const row = event.currentTarget.getBoundingClientRect();
    setPress({
      x: event.clientX - row.left,
      y: event.clientY - row.top,
      key: Date.now(),
    });
    // The ripple shows before the menu closes
    window.setTimeout(onPick, ENTRY_RIPPLE_PICK_MS);
  };
  return (
    <div className="relative cursor-pointer overflow-hidden rounded-08">
      {press && (
        <span
          key={press.key}
          aria-hidden
          className="entry-picker-ripple"
          style={{ left: press.x, top: press.y }}
        />
      )}
      <LineItemButton
        font="main-ui-action"
        presentational
        icon={icon}
        title={title}
        titleMaxLines={1}
        state={selected ? "selected" : "empty"}
        selectVariant="select-heavy"
        description={description ?? undefined}
        descriptionMaxLines={1}
        onMouseEnter={onHover}
        onMouseDown={pick}
        rightChildren={
          source ? (
            <Text
              font="secondary-body"
              color="text-03"
              wordWrap="whitespace-nowrap"
            >
              {source}
            </Text>
          ) : undefined
        }
        data-row-index={rowIndex}
        data-testid={testId}
      />
    </div>
  );
}

export default memo(EntryPickerPopover);
