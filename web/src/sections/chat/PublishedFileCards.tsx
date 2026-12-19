"use client";

import { useContext, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, useCreateModal } from "@opal/components";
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
import { codeSpan } from "@opal/utils";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { DownloadButton } from "@/sections/file-preview/DownloadButton";
import { LibraryFileCard } from "@/sections/library/LibraryChatItems";
import { PublishedFilesPanelContext } from "@/lib/chat/filesPanel";

const MAX_CARDS = 5;

interface PublishedFileCardsProps {
  files: PublishedFile[];
}

interface PublishedFileCardProps {
  file: PublishedFile;
  // Shows the path, which tells cards of one shown name apart
  showPath: boolean;
  onOpen: () => void;
}

/** One published file's card, with its download. */
function PublishedFileCard({ file, showPath, onOpen }: PublishedFileCardProps) {
  return (
    <LibraryFileCard
      artifactId={file.artifact_id}
      title={publishedFileLabel(file)}
      fileName={file.name}
      place={showPath ? codeSpan(publishedFilePath(file)) : ""}
      size={file.size}
      onOpen={onOpen}
      actions={
        <DownloadButton
          fileUrl={buildImgUrl(file.file_id)}
          fileName={file.name}
        />
      }
    />
  );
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
      {/* Two tiles on a line, one in a narrow column. The grid steps out to
          the card rail, so the file icons line up with the step icons. */}
      <div className="-mx-3 w-[calc(100%+1.5rem)]">
        <CardGrid columns="one-to-two-compact" gap={1}>
          {files
            .filter((file) => !listedOnly.has(file.file_id))
            .map((file) => (
              <PublishedFileCard
                key={file.file_id}
                file={file}
                showPath={sharingALabel.has(file.file_id)}
                onOpen={() => open(file)}
              />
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
