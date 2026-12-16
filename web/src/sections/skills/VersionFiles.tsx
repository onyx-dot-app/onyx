"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import type { Components } from "react-markdown";
import useSWRImmutable from "swr/immutable";
import { IconLoader } from "@opal/loaders";
import { FileTree, MessageCard, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  FileChange,
  SkillVersionFileResponse,
  SkillVersionPreviewResponse,
} from "@onyx-ai/shared/api";
import { DiffBody } from "@/lib/timeline/components/bodies/DiffBody";
import { markdownBody } from "@/lib/customize/skillMarkdown";
import {
  FileModeToggle,
  FilesCard,
  SKILL_MD,
} from "@/sections/customize/SkillBundleEditor";
import {
  FileText,
  firstLines,
  isMarkdownPath,
  MAX_SHOWN_LINES,
  skillFileLinks,
} from "@/sections/customize/SkillFileView";
import { type InstructionsDisplayMode } from "@/sections/skills/InstructionsDisplayModeToggle";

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
  /** A markdown file opens rendered. Without it, it opens as its source,
   * for a check of what the version holds. */
  rendered?: boolean;
}

interface VersionFiles {
  /** The files loaded, so an action that needs them can turn on. */
  ready: boolean;
  /** The Rendered and Markdown toggle of the open file, for a row above
   * the files. */
  controls: ReactNode;
  /** The files beside the open file, or the loading or error state. It
   * takes the free height of a flex column. */
  node: ReactNode;
}

/** The files of one version of a skill or plugin: the files by folder
 * beside the open file's text, or its diff from the version it is compared
 * with. */
export function useVersionFiles({
  pluginId,
  versionId,
  compare,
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
  // is added. A plugin's lists every file it has, a root SKILL.md included.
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
  const change = status.get(shown);

  const controls = (
    <FileModeToggle
      // A diff and a removed file have no rendered view.
      renders={
        ready &&
        !error &&
        isMarkdownPath(shown) &&
        change !== "modified" &&
        change !== "removed"
      }
      mode={mode}
      onModeChange={setMode}
    />
  );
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
    <FilesCard
      path={shown}
      tree={
        <FileTree
          // Another version starts with its own folders open.
          key={versionId}
          aria-label={t("files.ariaLabel")}
          paths={paths}
          pinned={SKILL_MD}
          selected={shown}
          onSelect={setSelected}
          describe={(path) => {
            const fileChange = status.get(path);
            return fileChange && t(`changes.status.${fileChange}`);
          }}
        />
      }
    >
      {change === "removed" ? (
        <Text as="p" font="secondary-body" color="text-03">
          {t("files.removedNote")}
        </Text>
      ) : (
        <FileView
          path={shown}
          url={SWR_KEYS.pluginVersionFile(pluginId, versionId, shown)}
          compare={compare}
          // Only a modified file has a different text in the base version.
          baseUrl={
            baseVersionId !== null && change === "modified"
              ? SWR_KEYS.pluginVersionFile(pluginId, baseVersionId, shown)
              : null
          }
          rendered={mode === "rendered"}
          links={skillFileLinks(shown, new Set(paths), setSelected)}
        />
      )}
    </FilesCard>
  ) : (
    <Section height="auto" className="min-h-40">
      <IconLoader />
    </Section>
  );
  return { ready, controls, node };
}

interface FileViewProps {
  path: string;
  url: string;
  compare: VersionCompare | null;
  /** The same file in the base version, for a modified file of a version
   * compare. */
  baseUrl: string | null;
  /** A markdown file shows rendered, not as its source. */
  rendered: boolean;
  /** How a rendered markdown file shows its links. */
  links: Partial<Components>;
}

/** A file's diff from the version it is compared with when that differs.
 * Else its text: markdown rendered with no front matter, one-line JSON
 * indented, other files highlighted, to `MAX_SHOWN_LINES`. */
function FileView({
  path,
  url,
  compare,
  baseUrl,
  rendered,
  links,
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
  if (error) {
    return (
      <MessageCard
        variant="error"
        title={t("loadError")}
        description={fetchErrorDetail(error) ?? undefined}
      />
    );
  }
  if (!data || (baseUrl !== null && !base.data)) return <IconLoader />;
  if (data.text === null) {
    return (
      <Text as="p" font="secondary-body" color="text-03">
        {t("notText")}
      </Text>
    );
  }
  const truncated = t("truncated", { count: MAX_SHOWN_LINES });
  const oldText =
    compare?.kind === "published"
      ? data.published_text
      : (base.data?.text ?? null);
  if (oldText !== null) {
    const [text, cut] = firstLines(data.text);
    const [oldShown, oldCut] = firstLines(oldText);
    return (
      <>
        <DiffBody
          title={path}
          oldText={oldShown}
          newText={text}
          copyText={data.text}
        />
        {(cut || oldCut) && (
          <Text as="p" font="secondary-body" color="text-03">
            {truncated}
          </Text>
        )}
      </>
    );
  }
  const markdown = rendered && isMarkdownPath(path);
  return (
    <FileText
      path={path}
      text={markdown ? markdownBody(data.text) : data.text}
      rendered={markdown}
      links={links}
      truncatedNote={truncated}
    />
  );
}
