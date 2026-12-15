"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  CompactMarkdown,
  InputTextArea,
  LineItemButton,
  Text,
} from "@opal/components";
import { Section, SplitCard, toast } from "@opal/layouts";
import { SvgFileText, SvgPlus, SvgTrash } from "@opal/icons";
import type { RichStr } from "@opal/types";
import type { PreparedSkillFilesUpload } from "@/lib/skills/bundleUpload";
import SkillFilesPicker from "@/sections/skills/SkillFilesPicker";
import InstructionsDisplayModeToggle, {
  type InstructionsDisplayMode,
} from "@/sections/skills/InstructionsDisplayModeToggle";
import SkillFileView, {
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
}

/** The files of a skill beside a viewer of the selected file. While editing,
 * SKILL.md is a text field and files can be added or removed. */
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

  return (
    <SplitCard
      minHeight={32}
      aside={
        files === null ? undefined : (
          <>
            <Section gap={0.25} alignItems="stretch" height="auto">
              {[{ path: SKILL_MD, size: null, upload: null }, ...listed].map(
                (file) => (
                  <LineItemButton
                    key={file.path}
                    icon={SvgFileText}
                    title={file.path}
                    titleMaxLines={1}
                    state={file.path === shown ? "selected" : "empty"}
                    selectVariant="select-heavy"
                    onClick={() => setSelected(file.path)}
                  />
                )
              )}
            </Section>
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
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="center"
        height="auto"
        gap={1}
      >
        <Text as="p" font="secondary-mono" color="text-03" maxLines={1}>
          {`/${shown}`}
        </Text>
        <Section
          flexDirection="row"
          justifyContent="end"
          alignItems="center"
          width="auto"
          height="auto"
          gap={0.5}
        >
          {(shown === SKILL_MD || (source && isMarkdownPath(shown))) && (
            <InstructionsDisplayModeToggle
              value={mode}
              onChange={onModeChange}
            />
          )}
          {editing && selectedFile && (
            <Button
              prominence="tertiary"
              icon={SvgTrash}
              disabled={busy}
              aria-label={t("removeFile", { name: shown })}
              tooltip={t("removeFile", { name: shown })}
              onClick={() => onRemove(selectedFile.path)}
            />
          )}
        </Section>
      </Section>
      {shown !== SKILL_MD ? (
        source && (
          <SkillFileView
            path={shown}
            source={source}
            rendered={mode === "rendered"}
            links={skillFileLinks(shown, paths, setSelected)}
          />
        )
      ) : mode === "raw" ? (
        <InputTextArea
          aria-label={t("editorLabel")}
          mono
          rows={18}
          value={text}
          onChange={(event) => onTextChange(event.target.value)}
          variant={!editing ? "readOnly" : busy ? "disabled" : "internal"}
        />
      ) : (
        <CompactMarkdown
          components={skillFileLinks(SKILL_MD, paths, setSelected)}
        >
          {preview}
        </CompactMarkdown>
      )}
    </SplitCard>
  );
}
