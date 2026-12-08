"use client";

import { useRef, type ReactNode } from "react";
import useSWR from "swr";
import { useInView } from "motion/react";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { getFileIcon } from "@/lib/utils";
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

// A text tile shows the start of its file: files up to this size
// load for it
const TILE_TEXT_MAX_BYTES = 256 * 1024;
const TILE_TEXT_CHARACTERS = 4000;
// A chat file never changes, so a tile's preview loads once per session. A
// fetcher returns null for a preview that fails: SWR keeps no errors in its
// cache, so a tile that mounts again would fetch the whole file again.
const TILE_PREVIEW_SWR_OPTIONS = {
  revalidateOnFocus: false,
  revalidateOnReconnect: false,
  revalidateIfStale: false,
  shouldRetryOnError: false,
};

interface TextTilePreviewProps {
  file: ThumbnailFile;
  // How the text shows: an SVG draws as its image
  format: "text" | "markdown" | "svg";
  // Shown when the text does not load
  fallback: ReactNode;
}

/**
 * The start of a text, markdown or CSV file as its tile's preview, scaled
 * down, or an SVG's image. It loads once the tile nears the view.
 */
function TextTilePreview({ file, format, fallback }: TextTilePreviewProps) {
  const ref = useRef<HTMLDivElement>(null);
  const near = useInView(ref, { margin: "200px", once: true });
  const { data } = useSWR(
    near ? SWR_KEYS.chatFileTileText(file.file_id) : null,
    async () => {
      try {
        // The preview's loader, which reads at most its format's limit
        const preview = await loadChatFilePreview(file.file_id, file.name);
        if (preview.kind === "code" && preview.render === "svg")
          return preview.text;
        if (preview.kind === "code" || preview.kind === "markdown")
          return preview.text.slice(0, TILE_TEXT_CHARACTERS);
        if (preview.kind === "csv")
          return preview.sheets[0].csv.slice(0, TILE_TEXT_CHARACTERS);
        return null;
      } catch {
        return null;
      }
    },
    TILE_PREVIEW_SWR_OPTIONS
  );
  return (
    <div
      ref={ref}
      inert
      className={cn(
        "relative h-full w-full overflow-hidden text-start pointer-events-none",
        // The text sits on a page; the icon on the tile's own background
        typeof data === "string" && "bg-background-neutral-00"
      )}
    >
      {typeof data === "string" && format === "svg" ? (
        <div className="h-full w-full p-4">
          <OutputImageThumbnail
            src={svgDataUrl(data)}
            fallback={<Section>{fallback}</Section>}
          />
        </div>
      ) : typeof data === "string" ? (
        <div className="absolute start-0 top-0 w-[222%] origin-top-left scale-45 p-5 rtl:origin-top-right">
          {format === "markdown" ? (
            <MarkdownFilePreview text={data} thumbnail />
          ) : (
            <div className="whitespace-pre-wrap">
              <Text
                as="p"
                font="secondary-mono"
                color="text-04"
                wordWrap="wrap-anywhere"
              >
                {data}
              </Text>
            </div>
          )}
        </div>
      ) : data === null ? (
        <Section>{fallback}</Section>
      ) : (
        <div className="h-full w-full bg-background-neutral-02" />
      )}
    </div>
  );
}

interface FileThumbnailProps {
  file: ThumbnailFile;
}

/**
 * A file's preview for its tile: the image, the first page drawn when it was
 * published, the start of a text file, or else its type's icon. The chat's
 * Files list and the Library both show it.
 */
export function FileThumbnail({ file }: FileThumbnailProps) {
  const FileIcon = getFileIcon(file.name);
  const format = resolveFilePreviewFormat(file.name, file.mime_type);
  const tileFormat =
    format.kind === "markdown"
      ? "markdown"
      : format.kind === "code" && format.render === "svg"
        ? "svg"
        : format.kind === "code" || format.kind === "csv"
          ? "text"
          : null;
  const icon = (
    <FileIcon
      size={32}
      className="size-8 stroke-text-03 @[40rem]:size-10 [&_*]:stroke-1"
    />
  );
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
      />
    );
  if (tileFormat !== null && file.size <= TILE_TEXT_MAX_BYTES)
    return <TextTilePreview file={file} format={tileFormat} fallback={icon} />;
  return icon;
}
