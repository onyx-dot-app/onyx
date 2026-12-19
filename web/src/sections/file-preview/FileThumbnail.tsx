"use client";

import { useRef, type ReactNode } from "react";
import useSWR from "swr";
import { useInView } from "motion/react";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { resolveFilePreviewFormat, svgDataUrl } from "@/lib/filePreview/format";
import { loadChatFilePreview } from "@/lib/filePreview/loadChatFilePreview";
import { SWR_KEYS } from "@/lib/swr-keys";
import { MarkdownFilePreview } from "@/sections/file-preview/MarkdownFilePreview";
import { OutputImageThumbnail } from "@/sections/output-panel/OutputTile";

// A larger text file shows its fallback, not its start
const TEXT_THUMBNAIL_MAX_BYTES = 256 * 1024;
const TEXT_THUMBNAIL_CHARACTERS = 4000;

/**
 * A stored file never changes, so a thumbnail loads once per session. A
 * loader returns null for a thumbnail that fails: SWR keeps no errors in its
 * cache, so a thumbnail that mounts again would fetch the whole file again.
 */
export const FILE_THUMBNAIL_SWR_OPTIONS = {
  revalidateOnFocus: false,
  revalidateOnReconnect: false,
  revalidateIfStale: false,
  shouldRetryOnError: false,
};

export interface FileThumbnailFile {
  fileId: string;
  name: string;
  mimeType: string | null;
  // A picture of the file's first page that the server drew
  thumbnailFileId?: string | null;
  // Null when not known
  size?: number | null;
}

interface LazyFileThumbnailProps<T> {
  swrKey: string;
  // Null: the file has no thumbnail of this kind, and the fallback shows
  load: () => Promise<T | null>;
  render: (data: T) => ReactNode;
  fallback: ReactNode;
  // Shown until the data loads
  placeholder?: ReactNode;
  // Added to the frame once the data loads
  loadedClassName?: string;
}

/**
 * A thumbnail that loads once its frame nears the view, through SWR. A
 * failed load shows the fallback. The frame is decorative and inert. A host
 * draws its own kinds of thumbnail with it, such as a PDF's first page.
 */
export function LazyFileThumbnail<T>({
  swrKey,
  load,
  render,
  fallback,
  placeholder = <div className="h-full w-full bg-background-neutral-02" />,
  loadedClassName,
}: LazyFileThumbnailProps<T>) {
  const ref = useRef<HTMLDivElement>(null);
  const near = useInView(ref, { margin: "200px", once: true });
  const { data } = useSWR(
    near ? swrKey : null,
    async () => {
      try {
        return await load();
      } catch {
        return null;
      }
    },
    FILE_THUMBNAIL_SWR_OPTIONS
  );
  const loaded = data !== undefined && data !== null;
  return (
    <div
      ref={ref}
      inert
      className={cn(
        "relative h-full w-full overflow-hidden text-start pointer-events-none",
        loaded && loadedClassName
      )}
    >
      {loaded ? (
        render(data)
      ) : data === null ? (
        <Section>{fallback}</Section>
      ) : (
        placeholder
      )}
    </div>
  );
}

type TextThumbnailFormat = "text" | "markdown" | "svg";

function textThumbnailFormat(
  file: FileThumbnailFile
): TextThumbnailFormat | null {
  const format = resolveFilePreviewFormat(
    file.name,
    file.mimeType ?? "application/octet-stream"
  );
  if (format.kind === "markdown") return "markdown";
  if (format.kind === "code" && format.render === "svg") return "svg";
  if (format.kind === "code" || format.kind === "csv") return "text";
  return null;
}

/** The start of a text, markdown or CSV file, or an SVG's source. */
async function loadThumbnailText(file: FileThumbnailFile) {
  // The preview's loader, which reads at most its format's limit
  const preview = await loadChatFilePreview(file.fileId, file.name);
  if (preview.kind === "code" && preview.render === "svg") return preview.text;
  if (preview.kind === "code" || preview.kind === "markdown")
    return preview.text.slice(0, TEXT_THUMBNAIL_CHARACTERS);
  if (preview.kind === "csv")
    return preview.sheets[0].csv.slice(0, TEXT_THUMBNAIL_CHARACTERS);
  return null;
}

interface FileThumbnailProps {
  file: FileThumbnailFile;
  // Shown when the file has no thumbnail, such as its type icon
  fallback: ReactNode;
  // How a picture fills the frame: whole, or cropped from the bottom
  fit?: "contain" | "cover-top";
  /**
   * A host's own thumbnail for the file, tried after the stored thumbnail
   * and an image, before the text kinds. Return null to skip. Draw it with
   * `LazyFileThumbnail`.
   */
  renderKind?: (file: FileThumbnailFile) => ReactNode | null;
}

/**
 * A file's picture for a tile or card: the thumbnail the server drew, an
 * image itself, the start of a text, markdown or CSV file scaled down, or an
 * SVG drawn from its source. Anything else shows the fallback. Content loads
 * once the frame nears the view.
 */
export function FileThumbnail({
  file,
  fallback,
  fit = "contain",
  renderKind,
}: FileThumbnailProps) {
  const isImage =
    resolveFilePreviewFormat(
      file.name,
      file.mimeType ?? "application/octet-stream"
    ).kind === "image";
  if (isImage || file.thumbnailFileId)
    return (
      <OutputImageThumbnail
        src={buildImgUrl(
          isImage ? file.fileId : (file.thumbnailFileId ?? file.fileId)
        )}
        fallback={fallback}
        fit={fit}
        lazy
      />
    );

  const hosted = renderKind?.(file);
  if (hosted !== null && hosted !== undefined) return hosted;

  const format = textThumbnailFormat(file);
  if (
    format === null ||
    (typeof file.size === "number" && file.size > TEXT_THUMBNAIL_MAX_BYTES)
  )
    return fallback;
  return (
    <LazyFileThumbnail
      swrKey={SWR_KEYS.chatFileTileText(file.fileId)}
      load={() => loadThumbnailText(file)}
      fallback={fallback}
      // The text sits on a page; the fallback on the tile's own background
      loadedClassName="bg-background-neutral-00"
      render={(text) =>
        format === "svg" ? (
          <div className="h-full w-full p-4">
            <OutputImageThumbnail
              src={svgDataUrl(text)}
              fallback={<Section>{fallback}</Section>}
            />
          </div>
        ) : (
          <div className="absolute start-0 top-0 w-[222%] origin-top-left scale-45 p-5 rtl:origin-top-right">
            {format === "markdown" ? (
              <MarkdownFilePreview text={text} thumbnail />
            ) : (
              <div className="whitespace-pre-wrap">
                <Text
                  as="p"
                  font="secondary-mono"
                  color="text-04"
                  wordWrap="wrap-anywhere"
                >
                  {text}
                </Text>
              </div>
            )}
          </div>
        )
      }
    />
  );
}
