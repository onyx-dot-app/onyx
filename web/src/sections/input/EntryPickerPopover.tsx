"use client";

import {
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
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
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { SvgSettings } from "@opal/icons";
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
  const [selectedIndex, setSelectedIndex] = useState(0);
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  // A pick clears the entries at once; the closing popover keeps its rows,
  // so it does not shrink to an empty bar as it fades out.
  const [shownSections, setShownSections] = useState(sections);
  if (open && shownSections !== sections) setShownSections(sections);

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
        // Wide enough for an agent's or skill's whole name on one line.
        width={90}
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
            sections: open ? sections : shownSections,
            selectedIndex,
            onSelect,
            onHover: setSelectedIndex,
            trigger,
            groupLabels: {
              skills: t("entryPickerPopover.skillsGroup.label"),
              integrations: t("entryPickerPopover.integrationsGroup.label"),
              agents: t("entryPickerPopover.agentsGroup.label"),
              placeholders: t("entryPickerPopover.placeholdersGroup.label"),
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
  /** Translated copy: this helper is not a component, so it cannot call `t`. */
  groupLabels: Record<keyof PickerSections, string>;
}

function buildMenuChildren({
  sections,
  selectedIndex,
  onSelect,
  onHover,
  trigger,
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
    {
      key: "agents",
      label: groupLabels.agents,
      entries: sections.agents ?? [],
    },
    {
      key: "placeholders",
      label: groupLabels.placeholders,
      entries: sections.placeholders ?? [],
    },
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
      const rowIndex = idx;
      const rowProps = {
        selected: rowIndex === selectedIndex,
        onHover: () => onHover(rowIndex),
        onPick: () => onSelect(entry),
        rowIndex,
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
        ) : entry.kind === "agent" ? (
          <EntryRow
            key={pickerEntryKey(entry)}
            {...rowProps}
            icon={({ size }) => <AgentAvatar agent={entry.agent} size={size} />}
            title={entry.agent.name}
            description={entry.agent.description || null}
            testId={`agent-picker-row-${entry.agent.id}`}
          />
        ) : entry.kind === "placeholder" ? (
          <EntryRow
            key={pickerEntryKey(entry)}
            {...rowProps}
            title={entry.token}
            description={entry.description}
            testId={`placeholder-picker-row-${entry.token}`}
          />
        ) : (
          <EntryRow
            key={pickerEntryKey(entry)}
            {...rowProps}
            icon={integrationLogo(entry.integration)}
            title={`${trigger}${entry.integration.name}`}
            description={entry.integration.description}
            testId={`integration-picker-row-${entry.integration.id}`}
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

interface EntryRowProps {
  title: string | RichStr;
  description: string | RichStr | null;
  /** An integration's logo; a skill row has none. */
  icon?: IconFunctionComponent;
  /** A skill's source display name, shown at the row's end. */
  source?: string | RichStr | null;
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
  testId,
  selected,
  onHover,
  onPick,
  rowIndex,
}: EntryRowProps) {
  return (
    <div className="cursor-pointer">
      <LineItemButton
        font="main-ui-action"
        presentational
        icon={icon}
        title={title}
        state={selected ? "selected" : "empty"}
        selectVariant="select-heavy"
        description={description ?? undefined}
        descriptionMaxLines={1}
        onMouseEnter={onHover}
        onMouseDown={(e) => {
          e.preventDefault();
          onPick();
        }}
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
