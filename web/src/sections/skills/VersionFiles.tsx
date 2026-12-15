"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import useSWRImmutable from "swr/immutable";
import { IconLoader } from "@opal/loaders";
import { CodePanel, MessageCard, Text } from "@opal/components";
import { Section, SplitCard } from "@opal/layouts";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  FileChange,
  SkillVersionFileResponse,
  SkillVersionPreviewResponse,
} from "@onyx-ai/shared/api";
import { getLanguageFromPath } from "@/lib/codeHighlight/language";
import { DiffBody } from "@/lib/timeline/components/bodies/DiffBody";
import { useCodeLines } from "@/lib/timeline/components/bodies/useCodeLines";
import { markdownBody } from "@/lib/customize/skillMarkdown";
import { SKILL_MD } from "@/sections/customize/SkillBundleEditor";
import {
  firstLines,
  isMarkdownPath,
  MAX_SHOWN_LINES,
  readableText,
} from "@/sections/customize/SkillFileView";
import FileTree from "@/sections/file-preview/FileTree";
import { MarkdownFilePreview } from "@/sections/file-preview/MarkdownFilePreview";
import InstructionsDisplayModeToggle, {
  type InstructionsDisplayMode,
} from "@/sections/skills/InstructionsDisplayModeToggle";

const README_MD = "README.md";

/** What the files of a version are compared with: the published version, as
 * a review does, or another version of the same skill. */
export type VersionCompare =
  | { kind: "published" }
  | { kind: "version"; versionId: string };

interface VersionFilesOptions {
  pluginId: string;
  versionId: string;
  /** Null shows each file's text with no comparison. */
  compare: VersionCompare | null;
  /** Fill the parent's height, with the files and the open file scrolling
   * apart. Without a height the view grows with the open file. */
  fill?: boolean;
  /** As `fill`, with the window's height less this many rem. */
  windowOffset?: number;
  /** A markdown file opens rendered. Without it, it opens as its source,
   * for a check of what the version holds. */
  rendered?: boolean;
}

interface VersionFiles {
  /** The files loaded, so an action that needs them can turn on. */
  ready: boolean;
  /** The files beside the open file, or the loading or error state. */
  node: ReactNode;
}

/** The files of one version of a skill or plugin: the files by folder
 * beside the open file's text, or its diff from the version it is compared
 * with. */
export function useVersionFiles({
  pluginId,
  versionId,
  compare,
  fill = false,
  windowOffset,
  rendered = false,
}: VersionFilesOptions): VersionFiles {
  const t = useTranslations("skills.reviewRequests");
  const versionCopy = useTranslations("skills.modals.versions");
  const [selected, setSelected] = useState<string | null>(null);
  const [mode, setMode] = useState<InstructionsDisplayMode>(
    rendered ? "rendered" : "raw"
  );
  const baseVersionId = compare?.kind === "version" ? compare.versionId : null;
  const preview = useSWRImmutable<SkillVersionPreviewResponse, Error>(
    SWR_KEYS.pluginVersion(pluginId, versionId),
    errorHandlingFetcher
  );
  const changes = useSWRImmutable<FileChange[], Error>(
    compare
      ? SWR_KEYS.pluginVersionChanges(pluginId, versionId, baseVersionId)
      : null,
    errorHandlingFetcher
  );
  const error = preview.error ?? changes.error;
  const ready = Boolean(preview.data && (!compare || changes.data));
  const status = new Map(changes.data?.map((file) => [file.path, file.status]));
  // A skill's preview lists only its supporting files, so its root SKILL.md
  // comes first. A plugin's lists every file it has, a root SKILL.md included.
  const isPlugin = Boolean(preview.data?.plugin);
  const listed = [
    ...(preview.data?.files ?? []),
    ...(changes.data ?? []).filter((file) => file.status === "removed"),
  ]
    .map((file) => file.path)
    .filter((path) => isPlugin || path !== SKILL_MD)
    .sort();
  const paths = isPlugin ? listed : [SKILL_MD, ...listed];
  // The file a reader starts with comes first. A comparison opens on a
  // file that differs.
  const starts = [SKILL_MD, README_MD].filter((path) => paths.includes(path));
  const first =
    [...starts, ...paths].find((path) => !compare || status.has(path)) ??
    starts[0] ??
    paths[0] ??
    SKILL_MD;
  const shown =
    selected !== null && paths.includes(selected) ? selected : first;

  const node = error ? (
    <MessageCard
      outerPadding={1}
      innerPadding={1}
      variant="error"
      title={versionCopy("preview.loadError.title")}
      description={
        fetchErrorDetail(error) ?? versionCopy("loadError.description")
      }
    />
  ) : ready ? (
    <SplitCard
      // A parent that sets the height can be shorter than this.
      minHeight={fill ? undefined : 32}
      fill={fill}
      windowOffset={windowOffset}
      resizable
      resizeLabel={t("files.resize")}
      asideWidth={16}
      aside={
        <FileTree
          // Another version opens with each of its folders open.
          key={versionId}
          paths={paths}
          selected={shown}
          onSelect={setSelected}
          openAll
          describe={(path) => {
            const change = status.get(path);
            return change && t(`changes.status.${change}`);
          }}
        />
      }
    >
      {status.get(shown) === "removed" ? (
        <>
          <FilePath path={shown} />
          <Text as="p" font="secondary-body" color="text-03">
            {t("files.removedNote")}
          </Text>
        </>
      ) : (
        <FileView
          key={shown}
          path={shown}
          url={SWR_KEYS.pluginVersionFile(pluginId, versionId, shown)}
          compare={compare}
          // Only a modified file has a different text in the base version.
          baseUrl={
            baseVersionId !== null && status.get(shown) === "modified"
              ? SWR_KEYS.pluginVersionFile(pluginId, baseVersionId, shown)
              : null
          }
          mode={mode}
          onModeChange={setMode}
          grow={fill || windowOffset !== undefined}
        />
      )}
    </SplitCard>
  ) : (
    <Section height="auto" className="min-h-40">
      <IconLoader />
    </Section>
  );
  return { ready, node };
}

interface FilePathProps {
  path: string;
  /** Controls at the end of the row, such as the markdown view toggle. */
  children?: ReactNode;
}

/** The open file's path from the root of the version, above its text. */
function FilePath({ path, children }: FilePathProps) {
  return (
    <Section
      flexDirection="row"
      justifyContent="between"
      alignItems="center"
      height="auto"
      gap={1}
      minHeight={2}
    >
      <Text
        as="p"
        font="secondary-mono"
        color="text-03"
        maxLines={1}
        overflowTooltip
      >
        {`/${path}`}
      </Text>
      {children}
    </Section>
  );
}

interface FileViewProps {
  path: string;
  url: string;
  compare: VersionCompare | null;
  /** The same file in the base version, for a modified file of a version
   * compare. */
  baseUrl: string | null;
  /** Whether a markdown file shows rendered or as its source. */
  mode: InstructionsDisplayMode;
  onModeChange: (mode: InstructionsDisplayMode) => void;
  /** The text grows to its full height, for a pane that scrolls. */
  grow: boolean;
}

/** A file's diff from the version it is compared with when that differs.
 * Else its path above its text: markdown rendered with no front matter,
 * one-line JSON indented, other files highlighted, to `MAX_SHOWN_LINES`. */
function FileView({
  path,
  url,
  compare,
  baseUrl,
  mode,
  onModeChange,
  grow,
}: FileViewProps) {
  const t = useTranslations("skills.reviewRequests.files");
  const file = useSWRImmutable<SkillVersionFileResponse, Error>(
    url,
    errorHandlingFetcher
  );
  const base = useSWRImmutable<SkillVersionFileResponse, Error>(
    baseUrl,
    errorHandlingFetcher
  );
  const { data } = file;
  const error = file.error ?? base.error;
  const oldText =
    compare?.kind === "published"
      ? (data?.published_text ?? null)
      : (base.data?.text ?? null);
  const markdown = isMarkdownPath(path);
  const rendered = markdown && mode === "rendered";
  const [text, cut] = firstLines(data?.text ?? "");
  const [oldShown, oldCut] = firstLines(oldText ?? "");
  const [readable, readableCut] = firstLines(
    readableText(path, data?.text ?? "")
  );
  const lines = useCodeLines(
    oldText !== null || rendered ? "" : readable,
    getLanguageFromPath(path)
  );
  if (error) {
    return (
      <MessageCard
        variant="error"
        title={t("loadError")}
        description={fetchErrorDetail(error) ?? undefined}
      />
    );
  }
  if (!data || (baseUrl !== null && !base.data))
    return (
      <>
        <FilePath path={path} />
        <IconLoader />
      </>
    );
  if (data.text === null) {
    return (
      <>
        <FilePath path={path} />
        <Text as="p" font="secondary-body" color="text-03">
          {t("notText")}
        </Text>
      </>
    );
  }
  const truncated = (
    <Text as="p" font="secondary-body" color="text-03">
      {t("truncated", { count: MAX_SHOWN_LINES })}
    </Text>
  );
  if (oldText !== null)
    return (
      <>
        <DiffBody
          title={path}
          oldText={oldShown}
          newText={text}
          copyText={data.text}
        />
        {(cut || oldCut) && truncated}
      </>
    );
  return (
    <>
      <FilePath path={path}>
        {markdown && (
          <InstructionsDisplayModeToggle value={mode} onChange={onModeChange} />
        )}
      </FilePath>
      {rendered ? (
        <Section padding={2} alignItems="stretch" height="auto">
          {/* The document alone: the pane scrolls it, and a version's files hold no image it could load. */}
          <MarkdownFilePreview text={markdownBody(readable)} thumbnail />
        </Section>
      ) : (
        <CodePanel flush>
          <CodePanel.Lines
            lineNumbers
            grow={grow}
            lines={lines}
            copyText={data.text}
          />
        </CodePanel>
      )}
      {readableCut && truncated}
    </>
  );
}
