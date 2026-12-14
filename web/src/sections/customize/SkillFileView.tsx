"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import useSWRImmutable from "swr/immutable";
import { IconLoader } from "@opal/loaders";
import {
  CodePanel,
  CompactMarkdown,
  MessageCard,
  Text,
} from "@opal/components";
import type { RichStr } from "@opal/types";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { getLanguageFromPath } from "@/lib/codeHighlight/language";
import {
  readUploadedFileText,
  type PreparedSkillFilesUpload,
} from "@/lib/skills/bundleUpload";
import type { SkillVersionFile } from "@/lib/skills/types";
import { useCodeLines } from "@/lib/timeline/components/bodies/useCodeLines";

/** The most lines a file shows. */
export const MAX_SHOWN_LINES = 2000;

/** The first `MAX_SHOWN_LINES` lines of a text, and whether it had more. */
export function firstLines(text: string): [string, boolean] {
  const lines = text.split("\n", MAX_SHOWN_LINES + 1);
  return lines.length > MAX_SHOWN_LINES
    ? [lines.slice(0, MAX_SHOWN_LINES).join("\n"), true]
    : [text, false];
}

export function isMarkdownPath(path: string): boolean {
  return getLanguageFromPath(path) === "markdown";
}

/** Where the text of a supporting file comes from. */
export type SkillFileSource =
  /** Added in this edit: read in the browser from its upload. */
  | { kind: "added"; upload: PreparedSkillFilesUpload; note: string | RichStr }
  /** Saved: read from the server. */
  | { kind: "saved"; url: string };

interface SkillFileViewProps {
  path: string;
  source: SkillFileSource;
  /** Shows a markdown file rendered, not as its source. */
  rendered: boolean;
}

/** The text of one supporting file of a skill. */
export default function SkillFileView({
  path,
  source,
  rendered,
}: SkillFileViewProps) {
  return source.kind === "added" ? (
    <AddedFileView
      path={path}
      upload={source.upload}
      note={source.note}
      rendered={rendered}
    />
  ) : (
    <SavedFileView path={path} url={source.url} rendered={rendered} />
  );
}

interface SavedFileViewProps {
  path: string;
  url: string;
  rendered: boolean;
}

function SavedFileView({ path, url, rendered }: SavedFileViewProps) {
  const t = useTranslations("customize.skillPage.contents");
  // A version does not change, so its files load once.
  const { data, error } = useSWRImmutable<SkillVersionFile, Error>(
    url,
    errorHandlingFetcher
  );
  if (error)
    return (
      <MessageCard
        variant="error"
        title={t("fileLoadFailed")}
        description={fetchErrorDetail(error) ?? undefined}
      />
    );
  if (!data) return <IconLoader />;
  if (data.text === null)
    return (
      <Text as="p" font="secondary-body" color="text-03">
        {t("notText")}
      </Text>
    );
  return <FileText path={path} text={data.text} rendered={rendered} />;
}

interface AddedFileViewProps {
  path: string;
  upload: PreparedSkillFilesUpload;
  /** Shown in place of a file that is not text. */
  note: string | RichStr;
  rendered: boolean;
}

interface ReadFile {
  upload: PreparedSkillFilesUpload;
  path: string;
  text: string | null;
}

function AddedFileView({ path, upload, note, rendered }: AddedFileViewProps) {
  const [read, setRead] = useState<ReadFile | null>(null);
  useEffect(() => {
    let current = true;
    readUploadedFileText(upload, path).then(
      (text) => {
        if (current) setRead({ upload, path, text });
      },
      (error: unknown) => {
        console.error("Failed to read an added skill file", error);
        if (current) setRead({ upload, path, text: null });
      }
    );
    return () => {
      current = false;
    };
  }, [upload, path]);

  // A read of another file is not this file's text.
  if (read?.upload !== upload || read.path !== path) return <IconLoader />;
  if (read.text === null)
    return (
      <Text as="p" font="secondary-body" color="text-03">
        {note}
      </Text>
    );
  return <FileText path={path} text={read.text} rendered={rendered} />;
}

interface FileTextProps {
  path: string;
  text: string;
  rendered: boolean;
}

/** The source highlighted by its extension, or a markdown file rendered. */
function FileText({ path, text, rendered }: FileTextProps) {
  const t = useTranslations("customize.skillPage.contents");
  const [shown, cut] = firstLines(text);
  const markdown = rendered && isMarkdownPath(path);
  const lines = useCodeLines(markdown ? "" : shown, getLanguageFromPath(path));
  const truncated = t("truncated", { count: MAX_SHOWN_LINES });
  if (markdown)
    return (
      <>
        <CompactMarkdown>{shown}</CompactMarkdown>
        {cut && (
          <Text as="p" font="secondary-body" color="text-03">
            {truncated}
          </Text>
        )}
      </>
    );
  return (
    <CodePanel>
      <CodePanel.Lines lineNumbers lines={lines} copyText={text} />
      {cut && <CodePanel.Footer title={truncated} />}
    </CodePanel>
  );
}
