"use client";

import { useCallback, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useElementWidth } from "@opal/hooks";
import { DOCX_PAGE_PX, useDocxShadow } from "@/lib/docx/hooks";
import { useChatFilePreview } from "@/lib/filePreview/hooks";
import {
  FilePreviewBody,
  FilePreviewScope,
} from "@/sections/file-preview/FilePreview";
import { FilePreviewLoading } from "@/sections/file-preview/FilePreviewLoading";
import { ScrollCanvas } from "@/sections/library/LibraryFileCanvas";
import { AskOnyxButton } from "@/sections/library/LibraryFileFallback";
import type { FileSource } from "@/sections/library/types";

// The slide renderer loads only when a deck opens
const SlideDeckPreview = dynamic(
  () => import("@/sections/file-preview/SlideDeckPreview"),
  {
    ssr: false,
    loading: () => <FilePreviewLoading />,
  }
);

const DOCX_PAGES_CSS = `
  section.docx {
    box-shadow: 0px 2px 12px 0px var(--shadow-02), 0px 0px 4px 1px var(--shadow-02);
  }
  section.docx + section.docx { margin-top: 1.5rem; }
`;

interface DocxPagesProps {
  buffer: ArrayBuffer;
  onError: () => void;
}

/** A Word file as paper pages, scaled down to fit a narrow canvas. */
function DocxPages({ buffer, onError }: DocxPagesProps) {
  const [frameRef, width] = useElementWidth<HTMLDivElement>();
  const hostRef = useRef<HTMLDivElement>(null);
  useDocxShadow(hostRef, buffer, DOCX_PAGES_CSS, onError);

  const zoom = width > 0 ? Math.min(1, width / DOCX_PAGE_PX) : 1;
  return (
    <ScrollCanvas>
      <div ref={frameRef} data-testid="library-file-docx" className="w-full">
        <div
          ref={hostRef}
          className="mx-auto"
          style={{ width: DOCX_PAGE_PX, zoom }}
        />
      </div>
    </ScrollCanvas>
  );
}

/**
 * A Word file drawn in the browser, a .pptx deck as slides, else the stored
 * PDF. Without a stored PDF the reader may ask the server to make it, which
 * starts a sandbox; it never starts on its own.
 */
function OfficePreview({ fileName, storedFileId }: FileSource) {
  // A Word file that the browser cannot draw shows its stored PDF
  const [docxFailed, setDocxFailed] = useState(false);
  const failDocx = useCallback(() => setDocxFailed(true), []);
  const preview = useChatFilePreview(storedFileId, fileName, {
    office: docxFailed ? "pdf" : "browser",
    autoConvert: false,
  });
  return (
    <FilePreviewBody
      preview={preview}
      fileName={fileName}
      variant="page"
      fallbackAction={<AskOnyxButton />}
      renderContent={(data, content) => {
        if (data.kind === "docx")
          return <DocxPages buffer={data.buffer} onError={failDocx} />;
        if (data.kind === "deck")
          return <SlideDeckPreview deck={data.deck} fileId={storedFileId} />;
        return content;
      }}
    />
  );
}

/**
 * A Word or PowerPoint file. Each version mounts its own view, so the old
 * bytes go.
 */
export default function LibraryOfficeView(source: FileSource) {
  return (
    <FilePreviewScope key={source.storedFileId}>
      <OfficePreview {...source} />
    </FilePreviewScope>
  );
}
