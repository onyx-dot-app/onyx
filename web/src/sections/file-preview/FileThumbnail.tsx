"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import useSWR from "swr";
import { useInView } from "motion/react";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { SvgCodeFile, SvgFileText, SvgImage } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { getFileIcon } from "@/lib/utils";
import { STARTER_STYLES } from "@/lib/library/starters";
import { libraryFileKind, type LibraryFileKind } from "@/lib/library/fileKind";
import { parseCsv } from "@/lib/csv";
import { OutputImageThumbnail } from "@/sections/output-panel/OutputTile";
import { resolveFilePreviewFormat, svgDataUrl } from "@/lib/filePreview/format";
import { loadChatFilePreview } from "@/lib/filePreview/loadChatFilePreview";
import { SWR_KEYS } from "@/lib/swr-keys";
import { MarkdownFilePreview } from "@/sections/file-preview/MarkdownFilePreview";

/** What a thumbnail reads of a chat file or a library file. */
export type ThumbnailFile = Pick<
  PublishedFile,
  "file_id" | "name" | "mime_type" | "size" | "thumbnail_file_id"
>;

type TileFormat = "markdown" | "text" | "csv" | "svg";

type TileContent =
  | { format: "markdown" | "text" | "svg"; text: string }
  | { format: "csv"; rows: string[][] };

// A text tile shows the start of its file: files up to this size
// load for it
const TILE_TEXT_MAX_BYTES = 256 * 1024;
const TILE_TEXT_CHARACTERS = 4000;
const TILE_CSV_LIMITS = { maxRows: 24, maxColumns: 8 };
// The width a tile lays its document out at before it scales it to the tile,
// so a page of text reads like a page
const DOCUMENT_WIDTH = 440;
// A chat file never changes, so a tile's preview loads once per session. A
// fetcher returns null for a preview that fails: SWR keeps no errors in its
// cache, so a tile that mounts again would fetch the whole file again.
const TILE_PREVIEW_SWR_OPTIONS = {
  revalidateOnFocus: false,
  revalidateOnReconnect: false,
  revalidateIfStale: false,
  shouldRetryOnError: false,
};

async function loadTileContent(
  file: ThumbnailFile,
  format: TileFormat
): Promise<TileContent | null> {
  try {
    // The preview's loader, which reads at most its format's limit
    const preview = await loadChatFilePreview(file.file_id, file.name);
    if (preview.kind === "code" && format === "svg")
      return { format, text: preview.text };
    if (preview.kind === "code" || preview.kind === "markdown")
      return {
        format: format === "markdown" ? "markdown" : "text",
        text: preview.text.slice(0, TILE_TEXT_CHARACTERS),
      };
    if (preview.kind === "csv")
      return {
        format: "csv",
        rows: parseCsv(preview.sheets[0].csv, TILE_CSV_LIMITS).rows,
      };
    return null;
  } catch {
    return null;
  }
}

/** The scale that fits `layoutWidth` into the element's width. */
function useFitScale(layoutWidth: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState({ scale: 0, height: 0 });
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () =>
      setBox({
        scale: element.clientWidth / layoutWidth,
        height: element.clientHeight,
      });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [layoutWidth]);
  return { ref, ...box };
}

interface ScaledDocumentProps {
  layoutWidth: number;
  children: ReactNode;
}

/** Lays its content out at `layoutWidth` and scales it down to the tile. */
function ScaledDocument({ layoutWidth, children }: ScaledDocumentProps) {
  const { ref, scale, height } = useFitScale(layoutWidth);
  return (
    <div ref={ref} className="relative h-full w-full overflow-hidden">
      {/* Hidden until measured, which happens before the first paint */}
      <div
        className={cn("absolute start-0 top-0", scale === 0 && "invisible")}
        // Zoom, not a transform: text lays out at its shown size, so small
        // print keeps its letter spacing
        style={
          scale > 0
            ? { width: layoutWidth, height: height / scale, zoom: scale }
            : { width: layoutWidth }
        }
      >
        {children}
      </div>
    </div>
  );
}

interface CsvTileProps {
  rows: string[][];
}

/** The first rows of a sheet as a small grid with a header row. */
function CsvTile({ rows }: CsvTileProps) {
  const [header, ...body] = rows;
  if (!header) return null;
  return (
    <table className="w-full border-separate border-spacing-0">
      <thead className="bg-background-neutral-02">
        <tr>
          {header.map((cell, column) => (
            <th
              key={column}
              className="border-b border-e border-border-01 px-3 py-2 text-start last:border-e-0"
            >
              <Text as="p" font="main-ui-action" color="text-04" maxLines={1}>
                {cell}
              </Text>
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {body.map((row, rowIndex) => (
          <tr key={rowIndex}>
            {header.map((_, column) => (
              <td
                key={column}
                className="border-b border-e border-border-01 px-3 py-2 last:border-e-0"
              >
                <Text as="p" font="main-ui-muted" color="text-04" maxLines={1}>
                  {row[column] ?? ""}
                </Text>
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

interface TextTilePreviewProps {
  file: ThumbnailFile;
  format: TileFormat;
  // Shown when the text does not load
  fallback: ReactNode;
}

/**
 * The start of a text file as its tile's preview: a markdown document, a
 * sheet's first rows, a web page or plain text, laid out at a page's width
 * and scaled down, or an SVG's image. It loads once the tile nears the view.
 */
function TextTilePreview({ file, format, fallback }: TextTilePreviewProps) {
  const ref = useRef<HTMLDivElement>(null);
  const near = useInView(ref, { margin: "200px", once: true });
  const { data } = useSWR(
    near ? SWR_KEYS.chatFileTileText(file.file_id) : null,
    () => loadTileContent(file, format),
    TILE_PREVIEW_SWR_OPTIONS
  );

  let content: ReactNode;
  if (data === undefined)
    content = <div className="h-full w-full bg-background-neutral-02" />;
  else if (data === null) content = <Section>{fallback}</Section>;
  else if (data.format === "svg")
    content = (
      <div className="h-full w-full p-4">
        <OutputImageThumbnail
          src={svgDataUrl(data.text)}
          fallback={<Section>{fallback}</Section>}
        />
      </div>
    );
  else
    content = (
      <ScaledDocument layoutWidth={DOCUMENT_WIDTH}>
        {data.format === "markdown" ? (
          <div className="p-6">
            <MarkdownFilePreview text={data.text} thumbnail />
          </div>
        ) : data.format === "csv" ? (
          <CsvTile rows={data.rows} />
        ) : (
          <div className="whitespace-pre-wrap p-6">
            <Text
              as="p"
              font="main-ui-mono"
              color="text-04"
              wordWrap="wrap-anywhere"
            >
              {data.text}
            </Text>
          </div>
        )}
      </ScaledDocument>
    );

  return (
    <div
      ref={ref}
      inert
      className={cn(
        "relative h-full w-full overflow-hidden text-start pointer-events-none",
        // The text sits on a page; the icon on the tile's own background
        data && data.format !== "svg" && "bg-background-neutral-01"
      )}
    >
      {content}
    </div>
  );
}

interface PlaceholderStyle {
  icon: IconFunctionComponent;
  fill: string;
  stroke: string;
}

const NEUTRAL = { fill: "bg-background-neutral-02", stroke: "stroke-text-03" };

// Keyed as the card's kind label is, so the two agree
const PLACEHOLDER_STYLES = {
  ...STARTER_STYLES,
  pdf: {
    icon: SvgFileText,
    fill: "bg-theme-red-01",
    stroke: "stroke-theme-red-05",
  },
  image: {
    icon: SvgImage,
    fill: "bg-theme-purple-01",
    stroke: "stroke-theme-purple-05",
  },
  code: { icon: SvgCodeFile, ...NEUTRAL },
  file: { icon: SvgFileText, ...NEUTRAL },
} satisfies Record<LibraryFileKind, PlaceholderStyle>;

interface PlaceholderPageProps {
  name: string;
}

function PlaceholderPage({ name }: PlaceholderPageProps) {
  const kind = libraryFileKind(name);
  const style = PLACEHOLDER_STYLES[kind];
  // An unknown kind still shows an audio or video file's own icon
  const Icon = kind === "file" ? getFileIcon(name) : style.icon;
  const dot = name.lastIndexOf(".");
  const extension = dot > 0 ? name.slice(dot + 1).toUpperCase() : null;
  return (
    <div
      data-testid="FileThumbnail/placeholder"
      className={cn("h-full w-full", style.fill)}
    >
      <Section gap={0.5}>
        <Icon
          size={32}
          className={cn("size-8 @[40rem]:size-10 [&_*]:stroke-1", style.stroke)}
        />
        {extension && (
          <Text font="secondary-action" color="text-03" maxLines={1}>
            {extension}
          </Text>
        )}
      </Section>
    </div>
  );
}

interface FileThumbnailProps {
  file: ThumbnailFile;
}

/**
 * A file's preview for its tile: the image, the first page drawn when it was
 * published, the start of a text file, or else a placeholder page. The chat's
 * Files list and the Library both show it.
 */
export function FileThumbnail({ file }: FileThumbnailProps) {
  const format = resolveFilePreviewFormat(file.name, file.mime_type);
  const tileFormat: TileFormat | null =
    format.kind === "markdown"
      ? "markdown"
      : format.kind === "csv"
        ? "csv"
        : format.kind === "code" && format.render === "svg"
          ? "svg"
          : format.kind === "code"
            ? "text"
            : null;
  const icon = <PlaceholderPage name={file.name} />;
  if (format.kind === "image")
    return (
      <OutputImageThumbnail
        src={buildImgUrl(file.file_id)}
        fallback={icon}
        lazy
      />
    );
  // The first page of a PDF, deck or Word file, drawn when it was published
  if (file.thumbnail_file_id)
    return (
      <OutputImageThumbnail
        src={buildImgUrl(file.thumbnail_file_id)}
        fallback={icon}
        lazy
        fit="page"
      />
    );
  if (tileFormat !== null && file.size <= TILE_TEXT_MAX_BYTES)
    return <TextTilePreview file={file} format={tileFormat} fallback={icon} />;
  return icon;
}
