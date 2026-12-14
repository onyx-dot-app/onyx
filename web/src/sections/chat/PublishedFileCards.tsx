"use client";

import { createContext, useContext, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import {
  AttachmentItemButton,
  Button,
  Card,
  useCreateModal,
} from "@opal/components";
import { SvgArrowRight } from "@opal/icons";
import PreviewModal from "@/sections/modals/PreviewModal";
import type { MinimalOnyxDocument } from "@/lib/search/types";
import {
  belongsToChat,
  filesSharingALabel,
  publishedFileLabel,
  publishedFilePath,
} from "@/lib/chat/publishedFiles";
import { Section } from "@opal/layouts";
import { codeSpan, markdown } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { DownloadButton } from "@/sections/file-preview/DownloadButton";
import { getFileIcon } from "@/lib/utils";
import { libraryFileKind } from "@/lib/library/fileKind";

export interface PublishedFilesPanel {
  chatId: string | null;
  openFile: (file: PublishedFile, pinVersion?: boolean) => void;
  showFiles: () => void;
}

/**
 * The chat's Files panel. The chat page and the shared view provide it; a
 * page without the panel (NRF) does not, and its cards preview in a modal.
 */
export const PublishedFilesPanelContext =
  createContext<PublishedFilesPanel | null>(null);

const MAX_CARDS = 5;

interface PublishedFileCardsProps {
  files: PublishedFile[];
}

/**
 * The files of one reply, one per artifact: a file that the reply saved more
 * than one time shows its last version, at the place of its first.
 */
function lastVersions(files: PublishedFile[]): PublishedFile[] {
  const last = new Map<string, PublishedFile>();
  for (const file of files) last.set(file.artifact_id ?? file.file_id, file);
  return [...last.values()];
}

/** The card's picture: an image file, or the first page drawn when a PDF,
 * deck or Word file was saved. */
function cardImage(file: PublishedFile): string | null {
  if (file.thumbnail_file_id) return buildImgUrl(file.thumbnail_file_id);
  return libraryFileKind(file.name) === "image"
    ? buildImgUrl(file.file_id)
    : null;
}

/** Whether the version made the file or edited it; null when unknown. */
function savedAs(file: PublishedFile): "created" | "edited" | null {
  if (file.version === null) return null;
  return file.version > 1 ? "edited" : "created";
}

/**
 * A card for each file that the reply saved. A click opens the file: in the
 * Files panel when the page has one, else in a modal.
 * With the panel, the first five files of the panel's chat show as cards,
 * and a button shows the panel's Files list. Another chat's file always shows
 * as a card, as that list leaves it out.
 */
export function PublishedFileCards({
  files: savedFiles,
}: PublishedFileCardsProps) {
  const t = useTranslations("chat.publishedFiles");
  const tKinds = useTranslations("library.kinds");
  const files = useMemo(() => lastVersions(savedFiles), [savedFiles]);
  const panel = useContext(PublishedFilesPanelContext);
  const previewModal = useCreateModal();
  const [previewing, setPreviewing] = useState<PublishedFile | null>(null);
  const open =
    panel?.openFile ??
    ((file: PublishedFile) => {
      setPreviewing(file);
      previewModal.toggle(true);
    });
  const presentingDocument = useMemo<MinimalOnyxDocument>(
    () => ({
      document_id: previewing?.file_id ?? "",
      semantic_identifier: previewing?.name ?? "",
    }),
    [previewing]
  );

  const sharingALabel = useMemo(() => filesSharingALabel(files), [files]);
  const chatFiles = panel
    ? files.filter((file) => belongsToChat(file, panel.chatId))
    : [];
  const listedOnly = new Set(
    chatFiles.slice(MAX_CARDS).map((file) => file.file_id)
  );

  return (
    <Section gap={0.5} alignItems="start" height="fit">
      <previewModal.Provider>
        {previewing && (
          <PreviewModal
            presentingDocument={presentingDocument}
            onClose={() => previewModal.toggle(false)}
          />
        )}
      </previewModal.Provider>
      {files
        .filter((file) => !listedOnly.has(file.file_id))
        .map((file) => {
          const image = cardImage(file);
          const action = savedAs(file);
          return (
            <div key={file.file_id} className="w-full max-w-md">
              <Card padding={0} border="solid">
                <AttachmentItemButton
                  {...(image
                    ? {
                        imageSrc: image,
                        imageAlt: stripBidiControls(file.name),
                      }
                    : { icon: getFileIcon(file.name) })}
                  title={publishedFileLabel(file)}
                  // The path tells cards of one shown name apart. Its code span
                  // is an LTR isolate, so it cannot reorder the rest of the line.
                  description={markdown(
                    [
                      sharingALabel.has(file.file_id)
                        ? codeSpan(publishedFilePath(file))
                        : "",
                      action ? t(`card.${action}`) : "",
                      tKinds(libraryFileKind(stripBidiControls(file.name))),
                    ]
                      .filter(Boolean)
                      .join(" · ")
                  )}
                  aria-label={t("card.preview.ariaLabel", {
                    name: stripBidiControls(file.name),
                  })}
                  onClick={() => open(file)}
                  rightChildren={
                    <DownloadButton
                      fileUrl={buildImgUrl(file.file_id)}
                      fileName={file.name}
                    />
                  }
                />
              </Card>
            </div>
          );
        })}
      {panel && chatFiles.length > MAX_CARDS && (
        <Button
          prominence="tertiary"
          size="sm"
          rightIcon={SvgArrowRight}
          onClick={panel.showFiles}
        >
          {t("viewAllButton.label", { count: chatFiles.length })}
        </Button>
      )}
    </Section>
  );
}
