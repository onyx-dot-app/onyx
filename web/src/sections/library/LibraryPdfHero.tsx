"use client";

import { Document, Page } from "react-pdf";
import { PDF_DOCUMENT_OPTIONS } from "@/lib/filePreview/pdfjs";

interface LibraryPdfHeroProps {
  blob: Blob;
  /** The page's drawn width in CSS pixels. */
  width: number;
  /** Shown when the PDF does not open. */
  fallback: React.ReactNode;
}

/** The first page of a PDF, drawn without its text or link layers. */
export default function LibraryPdfHero({
  blob,
  width,
  fallback,
}: LibraryPdfHeroProps) {
  return (
    <Document
      file={blob}
      options={PDF_DOCUMENT_OPTIONS}
      loading={null}
      error={fallback}
      noData={fallback}
    >
      <Page
        pageNumber={1}
        width={width}
        renderTextLayer={false}
        renderAnnotationLayer={false}
        loading={null}
        error={fallback}
      />
    </Document>
  );
}
