"use client";

import { type ReactNode, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  CompactMarkdown,
  FileTree,
  InputTextArea,
  Text,
} from "@opal/components";
import { Section, SplitCard, toast } from "@opal/layouts";
import { SvgPlus, SvgTrash } from "@opal/icons";
import type { RichStr } from "@opal/types";
import type { PreparedSkillFilesUpload } from "@/lib/skills/bundleUpload";
import SkillFilesPicker from "@/sections/skills/SkillFilesPicker";
import InstructionsDisplayModeToggle, {
  type InstructionsDisplayMode,
} from "@/sections/skills/InstructionsDisplayModeToggle";
import SkillFileView, {
  FileText,
  isMarkdownPath,
  skillFileLinks,
  type SkillFileSource,
} from "@/sections/customize/SkillFileView";

export const SKILL_MD = "SKILL.md";

export interface BundleFile {
  path: string;
  size: number | null;
  /** The upload that adds the file in this edit; null for a saved file. */
  upload: PreparedSkillFilesUpload | null;
}

/** The paths an upload adds: its entries, or its own name. */
export function uploadPaths(upload: PreparedSkillFilesUpload): string[] {
  return (upload.entries ?? [{ path: upload.displayName }]).map(
    (entry) => entry.path
  );
}

/** The files to list: the saved ones, then the added ones, where an added
 * path replaces a saved one, without the removed paths, sorted by path. */
export function bundleFiles(
  saved: readonly { path: string; size: number | null }[],
  added: readonly PreparedSkillFilesUpload[],
  removed: ReadonlySet<string>
): BundleFile[] {
  const byPath = new Map<string, BundleFile>();
  for (const file of saved)
    byPath.set(file.path, { path: file.path, size: file.size, upload: null });
  for (const upload of added)
    for (const entry of upload.entries ?? [
      { path: upload.displayName, size: upload.file.size },
    ])
      byPath.set(entry.path, { path: entry.path, size: entry.size, upload });
  return [...byPath.values()]
    .filter((file) => !removed.has(file.path))
    .sort((a, b) => a.path.localeCompare(b.path));
}

interface FileModeToggleProps {
  /** The open file has a rendered view. */
  renders: boolean;
  mode: InstructionsDisplayMode;
  onModeChange: (mode: InstructionsDisplayMode) => void;
}

/** The Rendered and Markdown toggle of the open file. Hidden, not removed,
 * for a file with no rendered view, so the controls beside it keep their
 * place. */
export function FileModeToggle({
  renders,
  mode,
  onModeChange,
}: FileModeToggleProps) {
  return (
    <div
      className={renders ? undefined : "invisible"}
      inert={!renders}
      aria-hidden={!renders || undefined}
    >
      <InstructionsDisplayModeToggle value={mode} onChange={onModeChange} />
    </div>
  );
}

interface FilesCardProps {
  /** The files, such as a `FileTree`. Without it, only the open file shows. */
  tree?: ReactNode;
  /** The open file, which names its pane. */
  path: string;
  /** The controls of the open file, at the end of its header. */
  controls?: ReactNode;
  children: ReactNode;
}

/** A tree of files beside a pane of the open file, in one card that takes
 * the free height of a flex column. A divider resizes the tree. */
export function FilesCard({ tree, path, controls, children }: FilesCardProps) {
  const t = useTranslations("customize.skillPage.contents");
  return (
    <SplitCard
      grow
      minHeight={24}
      resizable
      resizeLabel={t("resize")}
      aside={tree}
    >
      <Section
        // A new file opens at its top. A mode change keeps the place.
        key={path}
        role="region"
        aria-label={path}
        tabIndex={0}
        justifyContent="start"
        alignItems="stretch"
        height="auto"
        gap={1}
        grow={1}
        basis={0}
        // The header lines up with the first tree row.
        className="-mt-1 min-h-0 overflow-y-auto"
      >
        {/* The open file's path and controls stay at the top while the file
            scrolls under them, fading out at the header's bottom edge. 2rem:
            the height of a tree row. */}
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          height="auto"
          minHeight={2}
          gap={1}
          className="sticky top-0 z-10 shrink-0 bg-linear-to-b from-background-tint-00 from-70% to-transparent"
        >
          <Section
            alignItems="start"
            height="auto"
            grow={1}
            basis={0}
            className="min-w-0"
          >
            <Text
              font="secondary-mono"
              color="text-03"
              dir="ltr"
              maxLines={1}
              overflowTooltip
            >
              {path}
            </Text>
          </Section>
          {controls}
        </Section>
        {children}
      </Section>
    </SplitCard>
  );
}

interface SkillBundleEditorProps {
  /** The supporting files, without SKILL.md. Null when they are not known:
   * only SKILL.md shows, with no file list. */
  files: readonly BundleFile[] | null;
  editing: boolean;
  /** The SKILL.md source. */
  text: string;
  onTextChange: (text: string) => void;
  /** The instructions that the rendered view shows. */
  preview: string;
  mode: InstructionsDisplayMode;
  onModeChange: (mode: InstructionsDisplayMode) => void;
  busy: boolean;
  onAdd: (upload: PreparedSkillFilesUpload) => void;
  onRemove: (path: string) => void;
  onPreparingChange: (preparing: boolean) => void;
  /** What happens to an added file, shown in place of its contents when
   * they are not text. */
  addedFileNote: string | RichStr;
  /** The URL of a saved file's text; unset where every file is an upload, as
   * on the create page. */
  savedFileUrl?: (path: string) => string;
  /** The rows above the card. The controls of the shown file (the Rendered
   * and Markdown toggle and, while editing, Remove) sit in the file's own
   * header in the card, so the callback gets none. */
  header?: (controls: ReactNode) => ReactNode;
}

/** The files of a skill as a folder tree beside a viewer of the selected
 * file, with a divider that resizes the tree. While editing, SKILL.md is a
 * text field and files can be added or removed. */
export default function SkillBundleEditor({
  files,
  editing,
  text,
  onTextChange,
  preview,
  mode,
  onModeChange,
  busy,
  onAdd,
  onRemove,
  onPreparingChange,
  addedFileNote,
  savedFileUrl,
  header,
}: SkillBundleEditorProps) {
  const t = useTranslations("customize.skillPage.contents");
  const [selected, setSelected] = useState(SKILL_MD);
  const listed = (files ?? []).filter((file) => file.path !== SKILL_MD);
  const shown =
    selected === SKILL_MD || listed.some((file) => file.path === selected)
      ? selected
      : SKILL_MD;
  const selectedFile = listed.find((file) => file.path === shown);
  const source: SkillFileSource | undefined = selectedFile?.upload
    ? { kind: "added", upload: selectedFile.upload, note: addedFileNote }
    : selectedFile && savedFileUrl
      ? { kind: "saved", url: savedFileUrl(selectedFile.path) }
      : undefined;
  const paths = new Set([SKILL_MD, ...listed.map((file) => file.path)]);

  const renders = shown === SKILL_MD || (source && isMarkdownPath(shown));
  const controls = (
    <>
      <FileModeToggle
        renders={Boolean(renders)}
        mode={mode}
        onModeChange={onModeChange}
      />
      {editing && selectedFile && (
        <Button
          size="sm"
          prominence="tertiary"
          icon={SvgTrash}
          disabled={busy}
          aria-label={t("removeFile", { name: shown })}
          tooltip={t("removeFile", { name: shown })}
          onClick={() => onRemove(selectedFile.path)}
        />
      )}
    </>
  );

  return (
    <Section gap={2} alignItems="stretch" height="auto" grow={1}>
      {header?.(null)}
      <FilesCard
        path={shown}
        controls={controls}
        tree={
          files === null ? undefined : (
            <>
              <FileTree
                aria-label={t("files")}
                paths={[...paths]}
                pinned={SKILL_MD}
                selected={shown}
                onSelect={setSelected}
              />
              {editing && (
                <SkillFilesPicker
                  icon={SvgPlus}
                  label={t("addFile")}
                  disabled={busy}
                  onChange={onAdd}
                  onPreparingChange={onPreparingChange}
                  onError={(message) => toast.error(message)}
                />
              )}
            </>
          )
        }
      >
        {shown !== SKILL_MD ? (
          source && (
            <SkillFileView
              path={shown}
              source={source}
              rendered={mode === "rendered"}
              links={skillFileLinks(shown, paths, setSelected)}
            />
          )
        ) : mode === "rendered" ? (
          <CompactMarkdown
            components={skillFileLinks(SKILL_MD, paths, setSelected)}
          >
            {preview}
          </CompactMarkdown>
        ) : editing ? (
          <InputTextArea
            aria-label={t("editorLabel")}
            mono
            autoResize
            rows={18}
            value={text}
            onChange={(event) => onTextChange(event.target.value)}
            variant={busy ? "disabled" : "internal"}
          />
        ) : (
          <FileText
            path={SKILL_MD}
            text={text}
            rendered={false}
            links={skillFileLinks(SKILL_MD, paths, setSelected)}
          />
        )}
      </FilesCard>
    </Section>
  );
}
