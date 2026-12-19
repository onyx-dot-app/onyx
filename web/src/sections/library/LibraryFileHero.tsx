"use client";

import { lazy, Suspense, useCallback, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { useElementWidth } from "@opal/hooks";
import { cn } from "@opal/utils";
import { resolveFilePreviewFormat, svgDataUrl } from "@/lib/filePreview/format";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { DOCX_PAGE_PX, useDocxShadow } from "@/lib/docx/hooks";
import {
  fileExtension,
  fileHeroFamily,
  fileHeroSource,
  loadFileHero,
  type FileHeroData,
  type FileHeroFamily,
  type FileHeroFile,
} from "@/lib/library/fileHero";
import type { LibraryChild } from "@/lib/library/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { getFileIcon } from "@/lib/utils";
import { LazyFileThumbnail } from "@/sections/file-preview/FileThumbnail";
import { MarkdownFilePreview } from "@/sections/file-preview/MarkdownFilePreview";
import { OutputImageThumbnail } from "@/sections/output-panel/OutputTile";

const LibraryPdfHero = lazy(() => import("@/sections/library/LibraryPdfHero"));

// Most of a Word page's usual 1-inch margin, which the hero crops so the text
// fills the card.
const DOCX_CROP_PX = 72;
const DOCX_FIRST_PAGE_ONLY_CSS =
  "section.docx + section.docx { display: none; } section.docx { margin: 0; border-radius: 0; }";
const TYPE_ICON_PX = 44;

const FAMILY_TINT = {
  doc: { panel: "bg-theme-blue-01", icon: "stroke-theme-blue-05" },
  sheet: { panel: "bg-theme-green-01", icon: "stroke-theme-green-05" },
  slides: { panel: "bg-theme-orange-01", icon: "stroke-theme-orange-05" },
  pdf: { panel: "bg-theme-red-01", icon: "stroke-theme-red-05" },
  code: { panel: "bg-theme-purple-01", icon: "stroke-theme-purple-05" },
  image: { panel: "bg-theme-sky-01", icon: "stroke-theme-sky-05" },
  other: { panel: "bg-background-tint-02", icon: "stroke-text-03" },
} satisfies Record<FileHeroFamily, { panel: string; icon: string }>;

/** A Library row's stored file, for its hero; null for a folder. */
export function libraryFileHeroOf(row: LibraryChild): FileHeroFile | null {
  if (row.kind !== "file" || row.file_id === null) return null;
  return {
    name: row.name,
    mimeType: row.mime_type,
    fileId: row.file_id,
    thumbnailFileId: row.thumbnail_file_id ?? null,
    size: row.size,
  };
}

interface TypeHeroProps {
  file: FileHeroFile;
}

/** The file's type: its icon and extension on its family's tint. */
function TypeHero({ file }: TypeHeroProps) {
  const family = fileHeroFamily(file);
  const Icon = getFileIcon(file.name);
  const extension = fileExtension(file.name);
  return (
    <Section height="full" gap={1} className={FAMILY_TINT[family].panel}>
      <Icon
        size={TYPE_ICON_PX}
        className={cn(FAMILY_TINT[family].icon, "[&_*]:stroke-[1.25]")}
      />
      {extension && (
        <Text font="secondary-action" color="text-03">
          {extension.toUpperCase()}
        </Text>
      )}
    </Section>
  );
}

interface PaperProps {
  family: FileHeroFamily;
  children?: ReactNode;
}

/** A white page on the family's tint, cut at the bottom with a fade. */
function Paper({ family, children }: PaperProps) {
  return (
    <div className={cn("relative h-full w-full", FAMILY_TINT[family].panel)}>
      <div className="absolute inset-x-5 top-4 -bottom-1 overflow-hidden rounded-t-08 bg-background-neutral-00 shadow-box-01">
        {children}
        <div className="absolute inset-x-0 bottom-0 h-10 bg-linear-to-t from-background-neutral-00 to-transparent" />
      </div>
    </div>
  );
}

/** Content drawn at twice the size, then halved, so small type stays sharp. */
function HalfScale({ children }: { children: ReactNode }) {
  return (
    <div className="absolute start-0 top-0 w-[200%] origin-top-left scale-50 p-5 rtl:origin-top-right">
      {children}
    </div>
  );
}

function SheetHero({ rows }: { rows: string[][] }) {
  const columns = Math.max(...rows.map((row) => row.length));
  return (
    <HalfScale>
      <table className="w-full table-fixed border-collapse">
        <tbody>
          {rows.map((row, rowIndex) => (
            <tr
              key={rowIndex}
              className={cn(rowIndex === 0 && "bg-background-tint-02")}
            >
              {Array.from({ length: columns }, (_, column) => (
                <td
                  key={column}
                  className="border border-border-01 px-2 py-1 overflow-hidden"
                >
                  <Text
                    font={
                      rowIndex === 0 ? "secondary-action" : "secondary-body"
                    }
                    color={rowIndex === 0 ? "text-04" : "text-03"}
                    maxLines={1}
                  >
                    {row[column] ?? ""}
                  </Text>
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </HalfScale>
  );
}

function DocxHero({
  buffer,
  fallback,
}: {
  buffer: ArrayBuffer;
  fallback: ReactNode;
}) {
  const [frameRef, width] = useElementWidth<HTMLDivElement>();
  const hostRef = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);
  const fail = useCallback(() => setFailed(true), []);
  useDocxShadow(hostRef, buffer, DOCX_FIRST_PAGE_ONLY_CSS, fail);

  if (failed) return <>{fallback}</>;
  return (
    <div ref={frameRef} className="absolute inset-0">
      <div
        ref={hostRef}
        className="origin-top-left rtl:origin-top-right"
        style={{
          width: DOCX_PAGE_PX,
          transform: `scale(${
            width > 0 ? width / (DOCX_PAGE_PX - 2 * DOCX_CROP_PX) : 0
          }) translate(-${DOCX_CROP_PX}px, -${DOCX_CROP_PX}px)`,
        }}
      />
    </div>
  );
}

function PdfHero({ blob, fallback }: { blob: Blob; fallback: ReactNode }) {
  const [frameRef, width] = useElementWidth<HTMLDivElement>();
  return (
    <div ref={frameRef} className="absolute inset-0">
      {width > 0 && (
        <Suspense fallback={null}>
          <LibraryPdfHero blob={blob} width={width} fallback={fallback} />
        </Suspense>
      )}
    </div>
  );
}

interface LoadedHeroProps {
  file: FileHeroFile;
  data: FileHeroData;
}

function LoadedHero({ file, data }: LoadedHeroProps) {
  const family = fileHeroFamily(file);
  const typeHero = <TypeHero file={file} />;
  if (data.kind === "svg")
    return (
      <div className={cn("h-full w-full p-4", FAMILY_TINT[family].panel)}>
        <OutputImageThumbnail src={svgDataUrl(data.text)} fallback={typeHero} />
      </div>
    );
  return (
    <Paper family={family}>
      {data.kind === "sheet" ? (
        <SheetHero rows={data.rows} />
      ) : data.kind === "markdown" ? (
        <HalfScale>
          <MarkdownFilePreview text={data.text} thumbnail />
        </HalfScale>
      ) : data.kind === "text" ? (
        <HalfScale>
          <div className="whitespace-pre-wrap">
            <Text
              as="p"
              font="secondary-mono"
              color="text-04"
              wordWrap="wrap-anywhere"
            >
              {data.text}
            </Text>
          </div>
        </HalfScale>
      ) : data.kind === "pdf" ? (
        <PdfHero blob={data.blob} fallback={typeHero} />
      ) : (
        <DocxHero buffer={data.buffer} fallback={typeHero} />
      )}
    </Paper>
  );
}

interface LibraryFileHeroProps {
  file: FileHeroFile;
}

/**
 * A card's picture of a file: its stored thumbnail, an image itself, the
 * start of its content on a page (a sheet's first rows, a text or markdown
 * file's first lines, a PDF or Word file's first page), else its type icon on
 * its family's tint. Decorative: the card names the file.
 */
export default function LibraryFileHero({ file }: LibraryFileHeroProps) {
  const source = fileHeroSource(file);
  const typeHero = <TypeHero file={file} />;
  // An image is its own picture; another file can have a stored thumbnail
  const isImage =
    resolveFilePreviewFormat(
      file.name,
      file.mimeType ?? "application/octet-stream"
    ).kind === "image";
  const pictureId = isImage ? file.fileId : file.thumbnailFileId;
  return (
    <div
      aria-hidden
      inert
      data-testid="library-file-hero"
      data-hero-source={source}
      className="relative h-full w-full overflow-hidden pointer-events-none text-start"
    >
      {pictureId ? (
        <OutputImageThumbnail
          src={buildImgUrl(pictureId)}
          fallback={typeHero}
          fit="cover-top"
          lazy
        />
      ) : source === "none" ? (
        typeHero
      ) : (
        <LazyFileThumbnail
          swrKey={SWR_KEYS.libraryFileHero(file.fileId)}
          load={() => loadFileHero(file)}
          render={(data) => <LoadedHero file={file} data={data} />}
          fallback={typeHero}
          // Until it loads, an empty page on the tint
          placeholder={<Paper family={fileHeroFamily(file)} />}
        />
      )}
    </div>
  );
}
