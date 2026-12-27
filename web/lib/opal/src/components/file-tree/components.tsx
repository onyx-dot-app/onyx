"use client";

import { type KeyboardEvent, useId, useMemo, useRef, useState } from "react";
import { LineItemButton } from "@opal/components/buttons/line-item-button/components";
import { SvgChevronDown, SvgChevronRight, SvgFileText } from "@opal/icons";
import { Section } from "@opal/layouts/general/components";
import type { RichStr } from "@opal/types";

/** A tree with at most this many files starts with every folder open. */
const FEW_FILES = 10;

type FileTreeNode =
  | {
      kind: "folder";
      /** The folder's path with a trailing slash. */
      path: string;
      name: string;
      children: FileTreeNode[];
    }
  | { kind: "file"; path: string; name: string };

const collator = new Intl.Collator();
const byName = (a: FileTreeNode, b: FileTreeNode) =>
  collator.compare(a.name, b.name);

/** The paths under `prefix` as folders, then files, each sorted by name. */
function buildTree(paths: readonly string[], prefix: string): FileTreeNode[] {
  const folders = new Map<string, string[]>();
  const files: FileTreeNode[] = [];
  for (const path of paths) {
    const rest = path.slice(prefix.length);
    const slash = rest.indexOf("/");
    if (slash === -1) {
      files.push({ kind: "file", path, name: rest });
      continue;
    }
    const name = rest.slice(0, slash);
    const inside = folders.get(name);
    if (inside) inside.push(path);
    else folders.set(name, [path]);
  }
  return [...folders]
    .map(
      ([name, inside]): FileTreeNode => ({
        kind: "folder",
        path: `${prefix}${name}/`,
        name,
        children: buildTree(inside, `${prefix}${name}/`),
      })
    )
    .sort(byName)
    .concat(files.sort(byName));
}

/** The folders that hold `path`, each with a trailing slash. A folder's path
 * ends in a slash, which is not a folder inside it. */
function foldersOf(path: string | undefined): string[] {
  const parts = (path ?? "").replace(/\/$/, "").split("/").slice(0, -1);
  return parts.map((_, index) => `${parts.slice(0, index + 1).join("/")}/`);
}

interface FileTreeProps {
  /** Every file, by its full path; a `/` separates folders. */
  paths: readonly string[];
  selected: string | undefined;
  onSelect: (path: string) => void;
  /** A top-level file listed first, above the folders, such as an entry
   * file. A file of that name in a folder keeps its place. */
  pinned?: string;
  /** A line under a file's name, such as how a version changes it. */
  describe?: (path: string) => string | RichStr | undefined;
  /** The tree's accessible name. */
  "aria-label": string;
}

/** Files grouped by folder, each folder opening and closing. The selected
 * file's folders open, also when something else selects it. */
function FileTree({
  paths,
  selected,
  onSelect,
  pinned,
  describe,
  "aria-label": label,
}: FileTreeProps) {
  const treeRef = useRef<HTMLDivElement>(null);
  const groupIdBase = useId();
  // Decided once the tree first has files, so adding or removing files does
  // not open or close the folders the user left alone.
  const [few, setFew] = useState<boolean | null>(
    paths.length > 0 ? paths.length <= FEW_FILES : null
  );
  if (few === null && paths.length > 0) setFew(paths.length <= FEW_FILES);
  // Folders the user or a selection opened or closed; the others are open
  // only in a tree with few files.
  const [folderOpen, setFolderOpen] = useState<ReadonlyMap<string, boolean>>(
    () => new Map(foldersOf(selected).map((folder) => [folder, true]))
  );
  const [openedFor, setOpenedFor] = useState(selected);
  const [focused, setFocused] = useState<string | null>(null);
  if (selected !== openedFor) {
    setOpenedFor(selected);
    setFolderOpen(
      (current) =>
        new Map([
          ...current,
          ...foldersOf(selected).map((folder): [string, boolean] => [
            folder,
            true,
          ]),
        ])
    );
  }

  const isOpen = (folder: string) => folderOpen.get(folder) ?? few ?? false;
  const shows = (path: string) => foldersOf(path).every(isOpen);
  // Callers pass a new array each render, so the build keys on the paths'
  // text: typing elsewhere on the page does not rebuild the tree. A file name
  // can hold any character, so the key is JSON, not joined text.
  const pathsKey = JSON.stringify(paths);
  const nodes = useMemo(() => {
    const sorted = buildTree(JSON.parse(pathsKey) as string[], "");
    return [
      ...sorted.filter((node) => node.path === pinned),
      ...sorted.filter((node) => node.path !== pinned),
    ];
  }, [pathsKey, pinned]);
  // One item takes Tab: the last focused, else the selected, else the first.
  const tabStop =
    [focused, selected].find(
      (path) =>
        path != null &&
        shows(path) &&
        (path.endsWith("/")
          ? paths.some((other) => other.startsWith(path))
          : paths.includes(path))
    ) ?? nodes[0]?.path;

  function toggle(folder: string) {
    setFolderOpen(
      (current) =>
        new Map([...current, [folder, !(current.get(folder) ?? few ?? false)]])
    );
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const items = [
      ...(treeRef.current?.querySelectorAll<HTMLElement>('[role="treeitem"]') ??
        []),
    ];
    const index = items.findIndex((item) => item === event.target);
    const item = items[index];
    if (!item) return;
    const path = item.dataset.path ?? "";
    const expanded = item.getAttribute("aria-expanded");
    const level = Number(item.getAttribute("aria-level"));
    const rtl = item.closest("[dir]")?.getAttribute("dir") === "rtl";
    const key =
      rtl && event.key === "ArrowLeft"
        ? "ArrowRight"
        : rtl && event.key === "ArrowRight"
          ? "ArrowLeft"
          : event.key;
    let target: HTMLElement | undefined;
    if (key === "ArrowDown") target = items[index + 1];
    else if (key === "ArrowUp") target = items[index - 1];
    else if (key === "Home") target = items[0];
    else if (key === "End") target = items.at(-1);
    else if (key === "ArrowRight" && expanded === "false") toggle(path);
    else if (key === "ArrowRight" && expanded === "true")
      target = items[index + 1];
    else if (key === "ArrowLeft" && expanded === "true") toggle(path);
    else if (key === "ArrowLeft")
      target = items
        .slice(0, index)
        .reverse()
        .find(
          (other) => Number(other.getAttribute("aria-level")) === level - 1
        );
    else if (key !== "ArrowRight") return;
    event.preventDefault();
    target?.focus();
  }

  function renderNodes(level: number, children: FileTreeNode[]) {
    return children.map((node) => {
      const shared = {
        title: node.name,
        titleMaxLines: 1,
        font: "secondary-body" as const,
        role: "treeitem",
        "aria-level": level,
        "data-path": node.path,
        tabIndex: node.path === tabStop ? 0 : -1,
      };
      if (node.kind === "file")
        return (
          <LineItemButton
            key={node.path}
            {...shared}
            icon={SvgFileText}
            description={describe?.(node.path)}
            aria-selected={node.path === selected}
            // The open file: a neutral highlight and a bold name.
            interaction={node.path === selected ? "hover" : undefined}
            font={
              node.path === selected ? "secondary-action" : "secondary-body"
            }
            onClick={() => onSelect(node.path)}
          />
        );
      const open = isOpen(node.path);
      // The group follows its folder's row, so the row owns it by id.
      const groupId = `${groupIdBase}${encodeURIComponent(node.path)}`;
      return (
        <Section
          key={node.path}
          role="none"
          gap={0}
          alignItems="stretch"
          height="auto"
        >
          <LineItemButton
            {...shared}
            icon={open ? SvgChevronDown : SvgChevronRight}
            // Named by its row alone: the group it owns would join the name.
            aria-label={node.name}
            aria-expanded={open}
            aria-owns={open ? groupId : undefined}
            onClick={() => toggle(node.path)}
          />
          {open && (
            <Section
              id={groupId}
              role="group"
              gap={0}
              alignItems="stretch"
              width="auto"
              height="auto"
              className="ms-3 border-s border-border-01"
            >
              {renderNodes(level + 1, node.children)}
            </Section>
          )}
        </Section>
      );
    });
  }

  return (
    <Section
      ref={treeRef}
      role="tree"
      aria-label={label}
      gap={0}
      alignItems="stretch"
      height="auto"
      onKeyDown={onKeyDown}
      onFocus={(event) => {
        const path = event.target.dataset.path;
        if (path) setFocused(path);
      }}
    >
      {renderNodes(1, nodes)}
    </Section>
  );
}

export { FileTree, type FileTreeProps };
