"use client";

import { useEffect, useState } from "react";
import { LineItemButton } from "@opal/components";
import { SvgChevronDown, SvgChevronRight, SvgFileText } from "@opal/icons";
import { Section } from "@opal/layouts";

interface Folder {
  folders: Map<string, Folder>;
  files: string[];
}

function buildTree(paths: string[]): Folder {
  const root: Folder = { folders: new Map(), files: [] };
  for (const path of paths) {
    const parts = path.split("/");
    let folder = root;
    for (const name of parts.slice(0, -1)) {
      let next = folder.folders.get(name);
      if (!next) {
        next = { folders: new Map(), files: [] };
        folder.folders.set(name, next);
      }
      folder = next;
    }
    folder.files.push(path);
  }
  return root;
}

interface FolderItemsProps {
  folder: Folder;
  prefix: string;
  selected: string | undefined;
  expanded: Set<string>;
  onToggle: (folder: string) => void;
  onSelect: (path: string) => void;
}

/** A folder's subfolders, then its files; a subfolder's items are indented. */
function FolderItems({
  folder,
  prefix,
  selected,
  expanded,
  onToggle,
  onSelect,
}: FolderItemsProps) {
  return (
    <>
      {[...folder.folders.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([name, child]) => {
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
                  <FolderItems
                    folder={child}
                    prefix={key}
                    selected={selected}
                    expanded={expanded}
                    onToggle={onToggle}
                    onSelect={onSelect}
                  />
                </Section>
              )}
            </Section>
          );
        })}
      {folder.files.map((path) => (
        <LineItemButton
          key={path}
          icon={SvgFileText}
          title={path.slice(prefix.length)}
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
  /** The files' paths; folders come first, then top-level files by name. */
  paths: string[];
  selected: string | undefined;
  onSelect: (path: string) => void;
}

/** Memory files grouped by folder. The selected file's folders start open. */
export default function MemoryFileTree({
  paths,
  selected,
  onSelect,
}: MemoryFileTreeProps) {
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  // The selected file's folders open, also when a link selects it.
  useEffect(() => {
    const parts = (selected ?? "").split("/").slice(0, -1);
    if (parts.length === 0) return;
    setExpanded((current) => {
      const next = new Set(current);
      parts.forEach((_, index) =>
        next.add(`${parts.slice(0, index + 1).join("/")}/`)
      );
      return next;
    });
  }, [selected]);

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
        folder={buildTree(paths)}
        prefix=""
        selected={selected}
        expanded={expanded}
        onToggle={toggle}
        onSelect={onSelect}
      />
    </Section>
  );
}
