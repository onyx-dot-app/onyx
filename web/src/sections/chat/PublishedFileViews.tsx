"use client";

import type { RichStr } from "@opal/types";
import { memo, useMemo } from "react";
import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { CardGrid, Section } from "@opal/layouts";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { getFileIcon } from "@/lib/utils";
import { downloadFile } from "@/lib/download";
import {
  artifactKey,
  filesSharingALabel,
  publishedFileLabel,
  publishedFilePath,
} from "@/lib/chat/publishedFiles";
import { WorkspaceHome } from "@/sections/output-panel/WorkspaceHome";
import { OutputTileFrame } from "@/sections/output-panel/OutputTile";
import { useChatFilePreview } from "@/lib/filePreview/hooks";
import { textFilePreview } from "@/lib/filePreview/loadChatFilePreview";
import { useDocumentDraft } from "@/lib/chat/hooks";
import {
  FilePreviewBody,
  FilePreviewScope,
} from "@/sections/file-preview/FilePreview";
import { FileThumbnail } from "@/sections/file-preview/FileThumbnail";

interface PublishedFilesGridProps {
  // The newest version of each artifact, newest artifact first
  files: PublishedFile[];
  unseenFileIds: string[];
  // Shown in place of the tiles when `files` is empty
  emptyLabel: string | RichStr;
  onOpen: (file: PublishedFile) => void;
}

/**
 * The Files tab of the chat's right panel: output tiles for the files
 * the model published. Files of one shown name also show their path.
 */
export const PublishedFilesGrid = memo(function PublishedFilesGrid({
  files,
  unseenFileIds,
  emptyLabel,
  onOpen,
}: PublishedFilesGridProps) {
  const t = useTranslations("chat.rightPanel");
  const sharingALabel = useMemo(() => filesSharingALabel(files), [files]);

  return (
    <WorkspaceHome title={t("filesTab.description")} wide>
      {files.length === 0 && (
        <div role="status" className="text-center">
          <Text as="p" font="main-ui-muted" color="text-03">
            {emptyLabel}
          </Text>
        </div>
      )}
      <CardGrid columns="two-to-three">
        {files.map((file) => {
          const name = sharingALabel.has(file.file_id)
            ? publishedFilePath(file)
            : publishedFileLabel(file);
          const FileIcon = getFileIcon(file.name);
          const icon = (
            <FileIcon
              size={32}
              className="size-8 stroke-text-03 @[40rem]:size-10 [&_*]:stroke-1"
            />
          );
          return (
            <div
              key={artifactKey(file)}
              data-published-file={artifactKey(file)}
            >
              <OutputTileFrame
                label={t("filesTab.tile.ariaLabel", { name })}
                name={name}
                isUnseen={unseenFileIds.includes(file.file_id)}
                onOpen={() => onOpen(file)}
                onDownload={() =>
                  downloadFile(file.name, { url: buildImgUrl(file.file_id) })
                }
                preview={
                  <FileThumbnail
                    file={{
                      fileId: file.file_id,
                      name: file.name,
                      mimeType: file.mime_type,
                      // The first page of a PDF, deck or Word file, drawn
                      // when it was published
                      thumbnailFileId: file.thumbnail_file_id,
                      size: file.size,
                    }}
                    fallback={icon}
                  />
                }
              />
            </div>
          );
        })}
      </CardGrid>
    </WorkspaceHome>
  );
});

interface PublishedFilePreviewProps {
  file: Pick<PublishedFile, "file_id" | "name" | "title">;
}

function PublishedFilePreviewContent({ file }: PublishedFilePreviewProps) {
  const t = useTranslations("chat.publishedFiles");
  const preview = useChatFilePreview(file.file_id, file.name);

  return (
    <Section
      tabIndex={-1}
      role="region"
      aria-label={t("panel.preview.ariaLabel", {
        name: publishedFileLabel(file),
      })}
      data-published-preview={file.file_id}
      gap={0}
      justifyContent="start"
      alignItems="stretch"
      className="outline-none"
    >
      <FilePreviewBody preview={preview} fileName={file.name} />
    </Section>
  );
}

/**
 * A chat file's preview, the content of its tab: a published file, or an
 * uploaded file that the chat cites or that a question attached. Memoized on
 * the file, so streamed packets that change nothing in the panel do not
 * render it. Each file mounts its own preview: a tab that moves to another
 * version drops the old bytes, stops the old download and starts with fresh
 * controls.
 */
export const PublishedFilePreview = memo(function PublishedFilePreview({
  file,
}: PublishedFilePreviewProps) {
  return (
    <FilePreviewScope key={file.file_id}>
      <PublishedFilePreviewContent file={file} />
    </FilePreviewScope>
  );
});

interface DocumentDraftPreviewProps {
  id: string;
  name: string;
}

/**
 * A document that the model writes, while its text streams: the preview of
 * a stored file of its name, from the text so far.
 */
export function DocumentDraftPreview({
  id,
  name: tabName,
}: DocumentDraftPreviewProps) {
  const t = useTranslations("chat.publishedFiles");
  const draft = useDocumentDraft(id);
  const text = draft?.text ?? "";
  // The name can still stream after the tab opened.
  const name = draft?.name || tabName;
  const preview = useMemo(
    () => ({
      data: textFilePreview(name, text),
      error: undefined,
      isLoading: false,
      url: "",
      keepPrevious: false,
      retry: () => {},
      convert: async () => {},
    }),
    [name, text]
  );
  return (
    <Section
      tabIndex={-1}
      role="region"
      aria-label={t("panel.preview.ariaLabel", { name })}
      aria-busy
      gap={0}
      justifyContent="start"
      alignItems="stretch"
      className="outline-none"
    >
      <FilePreviewBody preview={preview} fileName={name} />
    </Section>
  );
}
