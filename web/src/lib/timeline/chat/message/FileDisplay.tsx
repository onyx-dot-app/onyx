"use client";

import { ReactNode, useState } from "react";
import { cn } from "@opal/utils";
import { ChatFileType, FileDescriptor } from "@/app/app/types";
import Attachment from "@/refresh-components/Attachment";
import { InMessageImage } from "@/app/app/components/files/images/InMessageImage";
import SpreadsheetContent from "@/components/tools/SpreadsheetContent";
import { MinimalOnyxDocument } from "@/lib/search/types";
import ExpandableContentWrapper from "@/components/tools/ExpandableContentWrapper";
import type { LibraryMention } from "@/lib/chat/types";
import { mentionKey } from "@/lib/chat/mentions";
import { LibraryAttachmentCard } from "@/sections/library/LibraryChatItems";

interface FileContainerProps {
  children: ReactNode;
  className?: string;
  id?: string;
}

interface FileDisplayProps {
  files: FileDescriptor[];
  /** The Library files and folders attached to the message. */
  libraryItems?: readonly LibraryMention[];
  setPresentingDocument: (document: MinimalOnyxDocument) => void;
}

function FileContainer({ children, className, id }: FileContainerProps) {
  return (
    <div
      id={id}
      className={cn("flex w-full flex-col items-end gap-2 py-2", className)}
    >
      {children}
    </div>
  );
}

export default function FileDisplay({
  files,
  libraryItems = [],
  setPresentingDocument,
}: FileDisplayProps) {
  const [close, setClose] = useState(true);
  const textFiles = files.filter(
    (file) =>
      file.type === ChatFileType.PLAIN_TEXT ||
      file.type === ChatFileType.DOCUMENT
  );
  const imageFiles = files.filter((file) => file.type === ChatFileType.IMAGE);
  const tabularFiles = files.filter(
    (file) => file.type === ChatFileType.TABULAR
  );

  return (
    <>
      {(textFiles.length > 0 || libraryItems.length > 0) && (
        <FileContainer id="onyx-file">
          {textFiles.map((file) => (
            <Attachment
              key={file.id}
              fileName={file.name || file.id}
              open={() =>
                setPresentingDocument({
                  document_id: file.id,
                  semantic_identifier: file.name ?? null,
                })
              }
            />
          ))}
          {libraryItems.map((item) => (
            <div key={mentionKey(item)} className="w-full max-w-sm">
              <LibraryAttachmentCard attachment={item} />
            </div>
          ))}
        </FileContainer>
      )}

      {imageFiles.length > 0 && (
        <FileContainer id="onyx-image">
          {imageFiles.map((file) => (
            <InMessageImage key={file.id} fileId={file.id} />
          ))}
        </FileContainer>
      )}

      {tabularFiles.length > 0 && (
        <FileContainer className="overflow-auto">
          {tabularFiles.map((file) =>
            close ? (
              <ExpandableContentWrapper
                key={file.id}
                fileDescriptor={file}
                close={() => setClose(false)}
                // All TABULAR files render via the parsed preview, which
                // dispatches on the response content type: spreadsheet JSON
                // (xlsx is a binary OOXML zip the browser can't decode as
                // text) or raw CSV passthrough. Display names are never
                // trusted — a renamed xlsx/csv still renders correctly.
                ContentComponent={SpreadsheetContent}
              />
            ) : (
              <Attachment
                key={file.id}
                open={() => setClose(true)}
                fileName={file.name || file.id}
              />
            )
          )}
        </FileContainer>
      )}
    </>
  );
}
