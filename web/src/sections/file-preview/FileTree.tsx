"use client";

import { useEffect, useState } from "react";
import { LineItemButton } from "@opal/components";
import {
  SvgChevronDown,
  SvgChevronRight,
  SvgFileText,
  SvgFolder,
  SvgFolderOpen,
} from "@opal/icons";
import { Section } from "@opal/layouts";

/** Each folder above the file at `path`, with a trailing slash. */
function foldersOf(path: string): string[] {
  const parts = path.split("/").slice(0, -1);
  return parts.map((_, index) => `${parts.slice(0, index + 1).join("/")}/`);
}

interface FolderItemsProps {
  paths: readonly string[];
  /** The folder's path with a trailing slash, or "" for the top level. */
  prefix: string;
  selected: string | undefined;
  expanded: Set<string>;
  describe: ((path: string) => string | undefined) | undefined;
  onToggle: (folder: string) => void;
  onSelect: (path: string) => void;
}

/** A folder's subfolders, then its files. A subfolder's items are indented. */
function FolderItems(props: FolderItemsProps) {
  const { paths, prefix, selected, expanded, describe, onToggle, onSelect } =
    props;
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
        const Chevron = open ? SvgChevronDown : SvgChevronRight;
        return (
          <Section key={key} gap={0} alignItems="stretch" height="auto">
            <LineItemButton
              icon={open ? SvgFolderOpen : SvgFolder}
              title={name}
              titleMaxLines={1}
              font="secondary-body"
              aria-expanded={open}
              rightChildren={<Chevron size={12} className="stroke-text-03" />}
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
            description={describe?.(path)}
            font="secondary-body"
            state={path === selected ? "selected" : "empty"}
            selectVariant="select-heavy"
            onClick={() => onSelect(path)}
          />
        ))}
    </>
  );
}

interface FileTreeProps {
  paths: readonly string[];
  selected: string | undefined;
  onSelect: (path: string) => void;
  /** Every folder starts open. Without it, only the selected file's do. */
  openAll?: boolean;
  /** A line under a file's name, such as how a version changes it. */
  describe?: (path: string) => string | undefined;
}

/** Files grouped by folder. The selected file's folders open, also when a
 * link selects it. */
export default function FileTree({
  paths,
  selected,
  onSelect,
  openAll = false,
  describe,
}: FileTreeProps) {
  const [expanded, setExpanded] = useState<Set<string>>(
    () => new Set(openAll ? paths.flatMap(foldersOf) : [])
  );

  useEffect(() => {
    setExpanded(
      (current) => new Set([...current, ...foldersOf(selected ?? "")])
    );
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
        paths={paths}
        prefix=""
        selected={selected}
        expanded={expanded}
        describe={describe}
        onToggle={toggle}
        onSelect={onSelect}
      />
    </Section>
  );
}
