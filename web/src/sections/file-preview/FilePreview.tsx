"use client";

import { memo, useCallback, useMemo, useState, type ReactNode } from "react";
import dynamic from "next/dynamic";
import { SWRConfig } from "swr";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  SvgLongWait,
  SvgNoResult,
  SvgNotFound,
  SvgOverflow,
  SvgPlugBroken,
} from "@opal/illustrations";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import type { ChatFilePreviewState } from "@/lib/filePreview/hooks";
import {
  MAX_RENDERED_MARKDOWN_CHARACTERS,
  resolveFilePreviewFormat,
  svgDataUrl,
} from "@/lib/filePreview/format";
import type { ChatFilePreviewData } from "@/lib/filePreview/loadChatFilePreview";
import FloatingFooter from "@/sections/file-preview/FloatingFooter";
import { DownloadButton } from "@/sections/file-preview/DownloadButton";
import { PreviewUnavailable } from "@/sections/file-preview/PreviewUnavailable";
import { FilePreviewLoading } from "@/sections/file-preview/FilePreviewLoading";
import { CodeFilePreview } from "@/sections/file-preview/CodeFilePreview";
import { MarkdownFilePreview } from "@/sections/file-preview/MarkdownFilePreview";
import { SpreadsheetPreview } from "@/sections/file-preview/SpreadsheetPreview";
import { ImagePreview } from "@/sections/file-preview/ImagePreview";

// An HTML preview is a static page: its inline styles and its data or blob
// images, fonts and media. No script runs and nothing loads from the network,
// so a page cannot send its contents to another site. Without scripts the
// sandbox also refuses a meta refresh, the one way a static page navigates
// itself without a click.
const HTML_PREVIEW_POLICY =
  "default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; form-action 'none'";

// A fixed prologue, so no text in the file can move the policy: before any
// of the file's content, the parser puts the meta in the document's head.
// Its own doctype keeps the page out of quirks mode; a later doctype in the
// file is ignored.
const HTML_PREVIEW_PROLOGUE = `<!DOCTYPE html><meta http-equiv="Content-Security-Policy" content="${HTML_PREVIEW_POLICY}">`;

// PDF.js loads only when a PDF opens
const PdfViewer = dynamic(() => import("@/sections/file-preview/PdfViewer"), {
  ssr: false,
  loading: () => <FilePreviewLoading />,
});

/**
 * Gives a preview its own SWR cache, so a file's bytes go when its preview
 * closes. Wrap each `useChatFilePreview` caller in it.
 */
export function FilePreviewScope({ children }: { children: ReactNode }) {
  const value = useMemo(() => ({ provider: () => new Map() }), []);
  return <SWRConfig value={value}>{children}</SWRConfig>;
}

/** Why a file shows a card in place of its preview. */
export type FilePreviewFallbackReason =
  | "loadError"
  | "unavailable"
  | "renderError"
  | "tooLarge"
  | "unsupported"
  | "notReady";

export interface FilePreviewFallback {
  reason: FilePreviewFallbackReason;
  fileName: string;
  // Loads the file again; only for `loadError`
  retry?: () => void;
  // Has the server convert the file now; only for `notReady`
  convert?: () => Promise<void>;
}

interface FilePreviewBodyProps {
  preview: ChatFilePreviewState;
  fileName: string;
  /** The host shows its own Download, so the preview's actions leave it out. */
  hideDownload?: boolean;
  /**
   * `panel`: the content fills the preview, with its actions in a footer.
   * `page`: each format's page form, with no footer, for a host that draws
   * the chrome around it.
   */
  variant?: "panel" | "page";
  /**
   * The previous file stays on screen while a new one loads. Use it with
   * `useChatFilePreview(..., keepPreviousData = true)`.
   */
  keepPrevious?: boolean;
  /**
   * Wraps or replaces the rendering of a loaded file. `content` is the
   * default rendering; return it to keep it. `failRender` shows the render
   * error card, as the default PDF and image views do when they fail.
   */
  renderContent?: (
    data: ChatFilePreviewData,
    content: ReactNode,
    failRender: () => void
  ) => ReactNode;
  /** Replaces the card of a file that does not show. */
  renderFallback?: (fallback: FilePreviewFallback) => ReactNode;
  /** More actions on the default card, after its download. */
  fallbackAction?: ReactNode;
}

const FALLBACK_CARDS = {
  loadError: {
    illustration: SvgPlugBroken,
    title: "error.title",
    description: "error.description",
  },
  unavailable: {
    illustration: SvgNotFound,
    title: "unavailable.title",
    description: "unavailable.description",
  },
  renderError: {
    illustration: SvgPlugBroken,
    title: "renderError.title",
    description: "renderError.description",
  },
  tooLarge: {
    illustration: SvgOverflow,
    title: "tooLarge.title",
    description: "tooLarge.description",
  },
  unsupported: {
    illustration: SvgNoResult,
    title: "unsupported.title",
    description: "unsupported.description",
  },
  notReady: {
    illustration: SvgLongWait,
    title: "notReady.title",
    description: "notReady.description",
  },
} as const satisfies Record<
  FilePreviewFallbackReason,
  { illustration: IconFunctionComponent; title: string; description: string }
>;

/**
 * A chat file's preview, below a header that the host draws: the content for
 * its format, with its download over its bottom or in a slot the host gives
 * (`PreviewActionsSlotContext`). Markdown, CSV, HTML and SVG show rendered.
 * The chat's right panel and the preview modal both show files through it,
 * and a page host through `variant="page"`. A file that does not load or
 * render shows one card with its download instead.
 */
export const FilePreviewBody = memo(function FilePreviewBody({
  preview,
  fileName,
  hideDownload = false,
  variant = "panel",
  keepPrevious = false,
  renderContent,
  renderFallback,
  fallbackAction,
}: FilePreviewBodyProps) {
  const t = useTranslations("chat.filePreview");
  const { data, error, isLoading, retry } = preview;
  const page = variant === "page";
  // Kept by the data they apply to, so a new version starts clean.
  const [failedData, setFailedData] = useState<ChatFilePreviewData | null>(
    null
  );
  // A drawing that the browser cannot render shows its source instead.
  const [sourceData, setSourceData] = useState<ChatFilePreviewData | null>(
    null
  );
  const renderFailed = data !== undefined && failedData === data;
  const showSource = data !== undefined && sourceData === data;
  const failRender = useCallback(() => setFailedData(data ?? null), [data]);
  const [converting, setConverting] = useState(false);
  const [convertFailed, setConvertFailed] = useState(false);

  async function convert() {
    setConverting(true);
    setConvertFailed(false);
    try {
      await preview.convert();
    } catch {
      setConvertFailed(true);
    } finally {
      setConverting(false);
    }
  }

  function fallback(reason: FilePreviewFallbackReason, name: string) {
    const card: FilePreviewFallback = {
      reason,
      fileName: name,
      retry: reason === "loadError" ? retry : undefined,
      convert: reason === "notReady" ? preview.convert : undefined,
    };
    if (renderFallback) return renderFallback(card);
    const { illustration, title, description } = FALLBACK_CARDS[reason];
    return (
      <PreviewUnavailable
        fileName={name}
        fileUrl={preview.url}
        illustration={illustration}
        title={t(title)}
        description={
          reason === "notReady" && convertFailed
            ? t("notReady.error")
            : t(description, {
                size: data?.kind === "tooLarge" ? data.limitMB : 0,
              })
        }
        onRetry={card.retry}
        action={
          reason === "notReady" ? (
            <>
              <Button
                prominence="secondary"
                size="lg"
                disabled={converting}
                onClick={() => void convert()}
              >
                {t("makePreviewButton.label")}
              </Button>
              {fallbackAction}
            </>
          ) : (
            fallbackAction
          )
        }
      />
    );
  }

  // With `keepPrevious`, `data` is the old file's while the new one loads.
  const loading = keepPrevious
    ? !data && !error
    : isLoading || (!data && !error);
  let content: ReactNode;
  let footer: ReactNode = null;
  if (loading) {
    // The server converts a Word or PowerPoint file on its first preview,
    // which can take much longer than a download
    content = (
      <FilePreviewLoading
        status={
          resolveFilePreviewFormat(fileName, "application/octet-stream")
            .kind === "office"
            ? t("preparing.status")
            : undefined
        }
      />
    );
  } else if (!data || (keepPrevious && error && !isLoading)) {
    content = fallback("loadError", fileName);
  } else if (data.kind === "unavailable") {
    content = fallback("unavailable", data.name);
  } else if (renderFailed) {
    content = fallback("renderError", data.name);
  } else if (
    data.kind === "tooLarge" ||
    data.kind === "unsupported" ||
    data.kind === "notReady"
  ) {
    content = fallback(data.kind, data.name);
  } else {
    const download =
      hideDownload || page ? null : (
        <DownloadButton fileUrl={preview.url} fileName={data.name} />
      );
    const downloadFooter = download && <FloatingFooter right={download} />;
    switch (data.kind) {
      case "code": {
        if (data.render === "svg" && !showSource) {
          content = (
            <ImagePreview
              src={svgDataUrl(data.text)}
              fileName={data.name}
              actions={download}
              variant={variant}
              onError={() => setSourceData(data)}
            />
          );
        } else if (data.render === "html") {
          // An empty sandbox: an opaque origin, no scripts, no forms, popups
          // or navigation of the chat page
          content = (
            <iframe
              title={data.name}
              srcDoc={HTML_PREVIEW_PROLOGUE + data.text}
              sandbox=""
              referrerPolicy="no-referrer"
              className="h-full w-full border-0 bg-background-neutral-00"
            />
          );
          footer = downloadFooter;
        } else {
          content = (
            <CodeFilePreview
              text={data.text}
              language={data.language}
              variant={page ? "page" : "frame"}
            />
          );
          if (!page)
            footer = (
              <FloatingFooter
                codeBackground={data.language !== "plaintext"}
                left={
                  <Text as="p" font="main-ui-body" color="text-03">
                    {t("lineCount.label", { count: data.lineCount })}
                  </Text>
                }
                right={download}
              />
            );
        }
        break;
      }
      case "markdown": {
        const tooLong = data.text.length > MAX_RENDERED_MARKDOWN_CHARACTERS;
        content = tooLong ? (
          <CodeFilePreview
            text={data.text}
            language="plaintext"
            variant={page ? "page" : "frame"}
          />
        ) : (
          <MarkdownFilePreview
            text={data.text}
            variant={page ? "page" : "frame"}
          />
        );
        footer = downloadFooter;
        break;
      }
      case "csv":
      case "spreadsheet":
        content = <SpreadsheetPreview sheets={data.sheets} />;
        footer = downloadFooter;
        break;
      case "pdf":
        content = <PdfViewer blob={data.blob} onError={failRender} />;
        footer = downloadFooter;
        break;
      case "docx":
        // No shared renderer: a host that asks for a Word file's bytes
        // renders them in `renderContent`.
        content = fallback("unsupported", data.name);
        break;
      case "image":
        content = (
          <ImagePreview
            src={preview.url}
            fileName={data.name}
            actions={download}
            variant={variant}
            onError={failRender}
          />
        );
        break;
    }
    if (renderContent) content = renderContent(data, content, failRender);
  }

  if (page) return <>{content}</>;
  return (
    <Section
      gap={0}
      justifyContent="start"
      alignItems="stretch"
      // Its own stacking context, so no preview paints over the host's
      // controls, such as the panel's resize handle
      className="relative isolate min-h-0 flex-1 overflow-hidden"
    >
      {content}
      {footer}
    </Section>
  );
});
