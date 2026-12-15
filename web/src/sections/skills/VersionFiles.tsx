"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import useSWRImmutable from "swr/immutable";
import { IconLoader } from "@opal/loaders";
import { CodePanel, LineItemButton, MessageCard, Text } from "@opal/components";
import { Section, SplitCard } from "@opal/layouts";
import { SvgFileText } from "@opal/icons";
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
import { SKILL_MD } from "@/sections/customize/SkillBundleEditor";
import {
  firstLines,
  MAX_SHOWN_LINES,
} from "@/sections/customize/SkillFileView";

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
}

interface VersionFiles {
  /** The files loaded, so an action that needs them can turn on. */
  ready: boolean;
  /** The file list beside the chosen file, or the loading or error state. */
  node: ReactNode;
}

/** The files of one version of a skill or plugin: a list beside the chosen
 * file's text, or its diff from the version it is compared with. */
export function useVersionFiles({
  pluginId,
  versionId,
  compare,
}: VersionFilesOptions): VersionFiles {
  const t = useTranslations("skills.reviewRequests");
  const versionCopy = useTranslations("skills.modals.versions");
  const [selected, setSelected] = useState(SKILL_MD);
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
  const shown = paths.includes(selected) ? selected : (paths[0] ?? SKILL_MD);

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
      minHeight={32}
      resizable
      resizeLabel={t("files.resize")}
      asideWidth={16}
      aside={
        <Section gap={0.25} alignItems="stretch" height="auto">
          {paths.map((path) => {
            const change = status.get(path);
            return (
              <LineItemButton
                key={path}
                icon={SvgFileText}
                title={path}
                titleMaxLines={1}
                description={change && t(`changes.status.${change}`)}
                state={path === shown ? "selected" : "empty"}
                selectVariant="select-heavy"
                onClick={() => setSelected(path)}
              />
            );
          })}
        </Section>
      }
    >
      {status.get(shown) === "removed" ? (
        <Text as="p" font="secondary-body" color="text-03">
          {t("files.removedNote")}
        </Text>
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

interface FileViewProps {
  path: string;
  url: string;
  compare: VersionCompare | null;
  /** The same file in the base version, for a modified file of a version
   * compare. */
  baseUrl: string | null;
}

/** A file's diff from the version it is compared with when that differs,
 * else its text, highlighted by its extension. Both stop at
 * `MAX_SHOWN_LINES`. */
function FileView({ path, url, compare, baseUrl }: FileViewProps) {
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
  const [text, cut] = firstLines(data?.text ?? "");
  const [oldShown, oldCut] = firstLines(oldText ?? "");
  const lines = useCodeLines(text, getLanguageFromPath(path));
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
  return (
    <>
      {oldText !== null ? (
        <DiffBody
          title={path}
          oldText={oldShown}
          newText={text}
          copyText={data.text}
        />
      ) : (
        <CodePanel>
          <CodePanel.Header title={path} copyText={data.text} />
          <CodePanel.Lines lineNumbers lines={lines} />
        </CodePanel>
      )}
      {(cut || oldCut) && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("truncated", { count: MAX_SHOWN_LINES })}
        </Text>
      )}
    </>
  );
}
