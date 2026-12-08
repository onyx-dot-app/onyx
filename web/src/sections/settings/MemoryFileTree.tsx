"use client";

import { useState } from "react";
import { LineItemButton } from "@opal/components";
import { SvgChevronDown, SvgChevronRight, SvgFileText } from "@opal/icons";
import { Section } from "@opal/layouts";

interface FolderItemsProps {
  paths: string[];
  /** The folder's path with a trailing slash; "" for the top level. */
  prefix: string;
  selected: string | undefined;
  expanded: Set<string>;
  onToggle: (folder: string) => void;
  onSelect: (path: string) => void;
}

/** A folder's subfolders, then its files; a subfolder's items are indented. */
function FolderItems(props: FolderItemsProps) {
  const { paths, prefix, selected, expanded, onToggle, onSelect } = props;
  const inside = paths.filter((path) => path.startsWith(prefix));
  const rest = (path: string) => path.slice(prefix.length);
  const folders = [
    ...new Set(
      inside
        .filter((p) => rest(p).includes("/"))
        .map((p) => rest(p).slice(0, rest(p).indexOf("/")))
    ),
  ].sort();
  return (
    <>
      {folders.map((name) => {
        const key = `${prefix}${name}/`;
        const open = expanded.has(key);
        return (
          <Section key={key} gap={0} alignItems="stretch" height="auto">
            <LineItemButton
              icon={open ? SvgChevronDown : SvgChevronRight}
              title={name}
              titleMaxLines={1}
              font="secondary-body"
              onClick={() => onToggle(key)}
            />
            {open && (
              <Section
                gap={0}
                alignItems="stretch"
                width="auto"
                height="auto"
                className="ms-3 border-s border-border-01"
              >
                <FolderItems {...props} prefix={key} />
              </Section>
            )}
          </Section>
        );
      })}
      {inside
        .filter((path) => !rest(path).includes("/"))
        .map((path) => (
          <LineItemButton
            key={path}
            icon={SvgFileText}
            title={rest(path)}
            titleMaxLines={1}
            font="secondary-body"
            state={path === selected ? "selected" : "empty"}
            selectVariant="select-heavy"
            onClick={() => onSelect(path)}
          />
        ))}
    </>
  );
}

interface MemoryFileTreeProps {
  paths: string[];
  selected: string | undefined;
  onSelect: (path: string) => void;
}

/** Memory files grouped by folder. The selected file's folders open, also
 * when a link selects it. */
export default function MemoryFileTree({
  paths,
  selected,
  onSelect,
}: MemoryFileTreeProps) {
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [expandedFor, setExpandedFor] = useState<string | undefined>();
  if (expandedFor !== selected) {
    setExpandedFor(selected);
    const parts = (selected ?? "").split("/").slice(0, -1);
    setExpanded((current) => {
      const next = new Set(current);
      parts.forEach((_, i) => next.add(`${parts.slice(0, i + 1).join("/")}/`));
      return next;
    });
  }

  function toggle(folder: string) {
    setExpanded((current) => {
      const next = new Set(current);
      if (!next.delete(folder)) next.add(folder);
      return next;
    });
  }

  return (
    <Section gap={0} alignItems="stretch" height="auto">
      <FolderItems
        paths={paths}
        prefix=""
        selected={selected}
        expanded={expanded}
        onToggle={toggle}
        onSelect={onSelect}
      />
    </Section>
  );
}
