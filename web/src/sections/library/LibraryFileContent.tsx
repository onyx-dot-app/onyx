"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import type { LineMarks, LiveHighlight } from "@/lib/library/live/highlight";
import { rehypeChangeMarks } from "@/lib/library/live/rehypeChangeMarks";
import {
  MAX_RENDERED_MARKDOWN_CHARACTERS,
  resolveFilePreviewFormat,
} from "@/lib/filePreview/format";
import { useChatFilePreview } from "@/lib/filePreview/hooks";
import type { AppLinkProps } from "@/lib/navigation/hooks";
import {
  FilePreviewBody,
  FilePreviewScope,
} from "@/sections/file-preview/FilePreview";
import { MarkdownFilePreview } from "@/sections/file-preview/MarkdownFilePreview";
import {
  DocumentPage,
  DocumentPaper,
  FillCanvas,
  LiveScrollScope,
  type DocumentMeta,
} from "@/sections/library/LibraryFileCanvas";
import {
  AskOnyxButton,
  AskOnyxLink,
} from "@/sections/library/LibraryFileFallback";
import type { FileSource } from "@/sections/library/types";
import { CodePaper, PlainText } from "@/sections/library/LibraryFileViews";
import LibraryOfficeView from "@/sections/library/LibraryOfficeView";

// The parser takes a lone CR as a line break and the server does not
const LONE_CARRIAGE_RETURN = /\r(?!\n)/;
// `[name]: url`, which a link or image elsewhere in the text can name. A
// footnote, `[^1]: text`, is not one.
const LINK_DEFINITION = /^ {0,3}\[(?!\^)[^\]\n]+\]:[ \t]*\S.*$/gm;
// The view of a page that follows the newest version stays mounted.
const LIVE_VIEW_KEY = "live";

/** A markdown document's title line, and its body without that line. */
interface MarkdownTitle {
  title: string | null;
  body: string;
}

/**
 * Splits off the first level-one heading, as Markdown. A heading inside a
 * code fence does not count, and one with a footnote stays in the body, beside
 * its note. Empty lines stand in for what each part leaves
 * out, so the line numbers of both stay. The title keeps the link definitions
 * of the document after its line, where they render nothing.
 */
export function splitMarkdownTitle(text: string): MarkdownTitle {
  const match = /^#[ \t]+\S.*$/m.exec(text);
  if (
    !match ||
    /```|~~~/.test(text.slice(0, match.index)) ||
    match[0].includes("[^")
  )
    return { title: null, body: text };
  const definitions = text.match(LINK_DEFINITION) ?? [];
  return {
    title: [
      text.slice(0, match.index).replace(/[^\n]+/g, "") + match[0],
      ...definitions,
    ].join("\n"),
    body:
      text.slice(0, match.index) + text.slice(match.index + match[0].length),
  };
}

interface MarkdownViewProps {
  text: string;
  fileName: string;
  meta: DocumentMeta;
  /** The change marks to draw, or null. */
  marks: LineMarks | null;
}

function MarkdownView({ text, fileName, meta, marks }: MarkdownViewProps) {
  const tLive = useTranslations("library.file.live");
  if (text.length > MAX_RENDERED_MARKDOWN_CHARACTERS)
    return (
      <DocumentPage title={fileName} meta={meta}>
        <PlainText text={text} />
      </DocumentPage>
    );
  const { title, body } = splitMarkdownTitle(text);
  const markdown = (part: string, partMarks: LineMarks | null) => (
    <MarkdownFilePreview
      text={part}
      variant="page"
      rehypePlugins={
        partMarks
          ? [
              [
                rehypeChangeMarks,
                {
                  marks: partMarks,
                  labels: {
                    added: tLive("changes.kind.added"),
                    changed: tLive("changes.kind.changed"),
                    removed: tLive("removedMark"),
                  },
                },
              ],
            ]
          : undefined
      }
    />
  );
  return (
    <DocumentPage
      title={
        title === null
          ? fileName
          : // The body shows each place of removed text.
            markdown(title, marks && { ...marks, removedBefore: [] })
      }
      meta={meta}
    >
      {markdown(body, marks)}
    </DocumentPage>
  );
}

interface PreviewContentProps extends FileSource {
  meta: DocumentMeta;
  /** Keep the old version on screen until the new one loads. */
  keepPrevious: boolean;
  highlight: LiveHighlight | null;
}

/** The files that `useChatFilePreview` loads: all but Word and PowerPoint. */
function PreviewContent({
  meta,
  keepPrevious,
  highlight,
  fileName,
  storedFileId,
}: PreviewContentProps) {
  const preview = useChatFilePreview(storedFileId, fileName, {
    keepPreviousData: keepPrevious,
  });
  return (
    <FilePreviewBody
      preview={preview}
      fileName={fileName}
      variant="page"
      fallbackAction={<AskOnyxButton />}
      renderContent={(data, content) => {
        switch (data.kind) {
          case "markdown":
            return (
              <MarkdownView
                text={data.text}
                fileName={fileName}
                meta={meta}
                marks={
                  highlight?.format === "markdown" &&
                  highlight.storedFileId === storedFileId &&
                  !preview.isLoading &&
                  !LONE_CARRIAGE_RETURN.test(data.text)
                    ? highlight.marks
                    : null
                }
              />
            );
          case "code":
            if (data.render === "svg")
              return <FillCanvas>{content}</FillCanvas>;
            if (data.render === "html")
              return (
                <FillCanvas>
                  <div
                    data-testid="library-file-html"
                    className="relative min-h-0 flex-1 overflow-hidden rounded-12 bg-background-neutral-00 shadow-02"
                  >
                    {content}
                  </div>
                </FillCanvas>
              );
            if (data.language === "plaintext")
              return (
                <DocumentPaper title={fileName} meta={meta}>
                  <PlainText text={data.text} />
                </DocumentPaper>
              );
            return (
              <CodePaper
                fileName={fileName}
                text={data.text}
                language={data.language}
              />
            );
          case "csv":
          case "spreadsheet":
          case "image":
            return <FillCanvas>{content}</FillCanvas>;
          default:
            return content;
        }
      }}
    />
  );
}

interface LibraryFileContentProps extends FileSource {
  /** A new chat with the file attached and a prompt about it. */
  askOnyxLink: AppLinkProps;
  mimeType: string | null;
  meta: DocumentMeta;
  /**
   * True while the page follows the newest version live: a version that
   * arrives keeps the view and the scroll position of the paper, and
   * Markdown and text keep the old version on screen until the new one
   * loads. False: each version mounts its own view, from the top.
   */
  followLive?: boolean;
  /** The marks of the version that arrived live, while it is on screen. */
  highlight?: LiveHighlight | null;
}

/**
 * A Library file, document first: text on paper, sheets and slides as
 * cards, all on a gray canvas. The route keys the page by the Library file.
 */
export default function LibraryFileContent({
  askOnyxLink,
  mimeType,
  meta,
  followLive = false,
  highlight = null,
  ...source
}: LibraryFileContentProps) {
  const format = resolveFilePreviewFormat(
    source.fileName,
    mimeType ?? "application/octet-stream"
  );
  const content: ReactNode =
    format.kind === "office" ? (
      <LibraryOfficeView {...source} />
    ) : (
      <FilePreviewScope>
        <PreviewContent
          {...source}
          meta={meta}
          keepPrevious={followLive}
          highlight={highlight}
        />
      </FilePreviewScope>
    );
  return (
    <Section
      key={followLive ? LIVE_VIEW_KEY : source.storedFileId}
      data-testid="library-file-content"
      alignItems="stretch"
      justifyContent="start"
      gap={0}
      className="bg-background-neutral-01"
    >
      <AskOnyxLink.Provider value={askOnyxLink}>
        {followLive ? <LiveScrollScope>{content}</LiveScrollScope> : content}
      </AskOnyxLink.Provider>
    </Section>
  );
}
