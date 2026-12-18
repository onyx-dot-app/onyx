"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import type { Components } from "react-markdown";
import useSWR from "swr";
import { IconLoader } from "@opal/loaders";
import {
  CodePanel,
  CompactMarkdown,
  LinkButton,
  MarkdownLink,
  MessageCard,
  Text,
} from "@opal/components";
import type { RichStr } from "@opal/types";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { getLanguageFromPath } from "@onyx-ai/shared/utils";
import { indentJson } from "@/lib/filePreview/indentJson";
import {
  readUploadedFileText,
  type PreparedSkillFilesUpload,
} from "@/lib/skills/bundleUpload";
import type { SkillFileResponse } from "@onyx-ai/shared/api";
import { useCodeLines } from "@/lib/timeline/components/bodies/useCodeLines";
import { URI_SCHEME_REGEX } from "@/lib/utils";
import { textOf } from "@/lib/answerText/codeBlocks";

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

/** A JSON file that is on one line, indented so that a person can read it.
 * Any other text as it is. */
export function readableText(path: string, text: string): string {
  return getLanguageFromPath(path) === "json" ? indentJson(text) : text;
}

/** The path in the skill that a link in the file at `from` names. Null for
 * a link with a scheme, an absolute path, an anchor alone, or a path out of
 * the skill. */
export function skillFilePath(from: string, href: string): string | null {
  const target = href.trim().split(/[?#]/, 1)[0] ?? "";
  if (!target || URI_SCHEME_REGEX.test(target) || target.startsWith("/"))
    return null;
  const parts = from.split("/").slice(0, -1);
  for (const segment of target.split("/")) {
    let part = segment;
    try {
      part = decodeURIComponent(segment);
    } catch {
      // A malformed escape is part of the name.
    }
    if (part === "" || part === ".") continue;
    if (part !== "..") parts.push(part);
    else if (parts.pop() === undefined) return null;
  }
  return parts.join("/");
}

/** Markdown links in the file at `from`: a link to a file of the skill opens
 * it with `open`, and a link with a scheme opens as `CompactMarkdown` opens
 * it. Any other link shows as text, because it has no page in the app. */
export function skillFileLinks(
  from: string,
  paths: ReadonlySet<string>,
  open: (path: string) => void
): Partial<Components> {
  return {
    a: (props) => {
      const href = props.href ?? "";
      const path = skillFilePath(from, href);
      if (path !== null && paths.has(path))
        return (
          <LinkButton external={false} onClick={() => open(path)}>
            {textOf(props.node?.children ?? [])}
          </LinkButton>
        );
      if (URI_SCHEME_REGEX.test(href.trim()))
        return <MarkdownLink {...props} />;
      return <>{props.children}</>;
    },
  };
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
  /** How a rendered markdown file shows its links. */
  links: Partial<Components>;
}

/** The text of one supporting file of a skill. */
export default function SkillFileView({
  path,
  source,
  rendered,
  links,
}: SkillFileViewProps) {
  return source.kind === "added" ? (
    <AddedFileView
      path={path}
      upload={source.upload}
      note={source.note}
      rendered={rendered}
      links={links}
    />
  ) : (
    <SavedFileView
      path={path}
      url={source.url}
      rendered={rendered}
      links={links}
    />
  );
}

interface SavedFileViewProps {
  path: string;
  url: string;
  rendered: boolean;
  links: Partial<Components>;
}

function SavedFileView({ path, url, rendered, links }: SavedFileViewProps) {
  const t = useTranslations("customize.skillPage.contents");
  const { data, error } = useSWR<SkillFileResponse, Error>(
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
  return (
    <FileText path={path} text={data.text} rendered={rendered} links={links} />
  );
}

interface AddedFileViewProps {
  path: string;
  upload: PreparedSkillFilesUpload;
  /** Shown in place of a file that is not text. */
  note: string | RichStr;
  rendered: boolean;
  links: Partial<Components>;
}

interface ReadFile {
  upload: PreparedSkillFilesUpload;
  path: string;
  text: string | null;
}

function AddedFileView({
  path,
  upload,
  note,
  rendered,
  links,
}: AddedFileViewProps) {
  const [read, setRead] = useState<ReadFile | null>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reads the text of the added file from its upload, and drops a read that finishes after the file changed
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
  return (
    <FileText path={path} text={read.text} rendered={rendered} links={links} />
  );
}

interface FileTextProps {
  path: string;
  text: string;
  rendered: boolean;
  links: Partial<Components>;
  /** The note under a text cut at `MAX_SHOWN_LINES`, where the reader has
   * another way to the whole file. */
  truncatedNote?: string | RichStr;
}

/** The source highlighted by its extension, or a markdown file rendered. It
 * fills the viewer pane, which scrolls it. */
export function FileText({
  path,
  text,
  rendered,
  links,
  truncatedNote,
}: FileTextProps) {
  const t = useTranslations("customize.skillPage.contents");
  const [shown, cut] = firstLines(readableText(path, text));
  const markdown = rendered && isMarkdownPath(path);
  const lines = useCodeLines(markdown ? "" : shown, getLanguageFromPath(path));
  const truncated = truncatedNote ?? t("truncated", { count: MAX_SHOWN_LINES });
  if (markdown)
    return (
      <>
        <CompactMarkdown components={links}>{shown}</CompactMarkdown>
        {cut && (
          <Text as="p" font="secondary-body" color="text-03">
            {truncated}
          </Text>
        )}
      </>
    );
  return (
    <CodePanel bare>
      <CodePanel.Lines lineNumbers grow lines={lines} copyText={text} />
      {cut && <CodePanel.Footer title={truncated} />}
    </CodePanel>
  );
}
