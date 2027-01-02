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
import { CardGrid, Section } from "@opal/layouts";
import { codeSpan, markdown } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { DownloadButton } from "@/sections/file-preview/DownloadButton";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { getFileIcon } from "@/lib/utils";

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

// A name's extension as a type label, only when it is ASCII letters and
// digits once bidi controls are stripped: the model chose the name, and other
// characters could reorder the description's line
function fileTypeLabel(fileName: string): string {
  const name = stripBidiControls(fileName);
  const dot = name.lastIndexOf(".");
  const extension = dot > 0 ? name.slice(dot + 1) : "";
  return /^[a-z0-9]+$/i.test(extension) ? extension.toUpperCase() : "";
}

/**
 * A download card for each file the model published. A click opens the
 * file's preview: in the Files panel when the page has one, else in a modal.
 * With the panel, the first five files of the panel's chat show as cards,
 * and a button shows the panel's Files list. Another chat's file always shows
 * as a card, as that list leaves it out.
 */
export function PublishedFileCards({ files }: PublishedFileCardsProps) {
  const t = useTranslations("chat.publishedFiles");
  const formatBytes = useFormatBytes();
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
      {/* A grid of tiles 4px apart: two on a line, one in a column too narrow
          for two. It steps out 12px on each side to the card rail, so the
          file icons line up with the step icons. */}
      <div className="-mx-3 w-[calc(100%+1.5rem)]">
        <CardGrid columns="one-to-two-compact" gap={1}>
          {files
            .filter((file) => !listedOnly.has(file.file_id))
            .map((file) => (
              <Card key={file.file_id} padding={0}>
                <AttachmentItemButton
                  border="solid"
                  icon={getFileIcon(file.name)}
                  // A flex item: stripped, not isolated
                  title={publishedFileLabel(file)}
                  // The path tells cards of one shown name apart. Its code span
                  // is an LTR isolate, so it cannot reorder the type and size.
                  description={markdown(
                    [
                      sharingALabel.has(file.file_id)
                        ? codeSpan(publishedFilePath(file))
                        : "",
                      fileTypeLabel(file.name),
                      formatBytes(file.size),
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
            ))}
        </CardGrid>
      </div>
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
