"use client";

import { IconLoader } from "@opal/loaders";
import { useMemo, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import type { ProjectFile } from "@/lib/projects/types";
import { UserFileStatus } from "@/lib/projects/types";
import { isFilePending } from "@/lib/projects/utils";
import { isImageFile } from "@/lib/utils";
import { cn } from "@opal/utils";
import { SvgFileText, SvgX } from "@opal/icons";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { Interactive, Hoverable } from "@opal/core";
import { AttachmentItemButton, Button, ProgressRing } from "@opal/components";
import { Section } from "@opal/layouts";
import { useUploadProgress } from "@/lib/upload/progress";

interface RemovableProps {
  onRemove?: () => void;
  children: React.ReactNode;
}

function Removable({ onRemove, children }: RemovableProps) {
  const t = useTranslations("cards");

  if (!onRemove) {
    return <>{children}</>;
  }

  return (
    <Hoverable.Root group="fileCard" width="fit">
      <div className="relative">
        <div className="absolute -start-1 -top-1 z-10">
          <Hoverable.Item group="fileCard" variant="appear-on-hover">
            <Button
              icon={SvgX}
              size="2xs"
              tooltip={t("file.remove.label")}
              aria-label={t("file.remove.label")}
              onClick={(e) => {
                e.stopPropagation();
                onRemove();
              }}
            />
          </Hoverable.Item>
        </div>
        {children}
      </div>
    </Hoverable.Root>
  );
}

interface FileThumbnailProps {
  className: string;
  label: string;
  onClick?: () => void;
  children: React.ReactNode;
}

/** Renders the thumbnail as a button only when it can be opened. */
function FileThumbnail({
  className,
  label,
  onClick,
  children,
}: FileThumbnailProps) {
  if (!onClick) return <div className={className}>{children}</div>;

  return (
    <button
      type="button"
      className={className}
      aria-label={label}
      onClick={onClick}
    >
      {children}
    </button>
  );
}

interface ImageFileCardProps {
  file: ProjectFile;
  imageUrl: string | null;
  removeFile?: (fileId: string) => void;
  onFileClick?: (file: ProjectFile) => void;
  isProcessing?: boolean;
  compact?: boolean;
  removable: boolean;
  uploadProgress: number | undefined;
}
function ImageFileCard({
  file,
  imageUrl,
  removeFile,
  onFileClick,
  isProcessing = false,
  compact = false,
  removable,
  uploadProgress,
}: ImageFileCardProps) {
  // Compact, it has the height of a file card: 2.875rem with the border.
  const sizeClass = compact ? "h-11.5 w-11.5" : "h-20 w-20";
  const loaderSize = compact ? "h-5 w-5" : "h-8 w-8";
  const iconSize = compact ? "h-5 w-5" : "h-8 w-8";
  const [imgError, setImgError] = useState(false);

  return (
    <Removable
      onRemove={removeFile && removable ? () => removeFile(file.id) : undefined}
    >
      <FileThumbnail
        className={cn(
          sizeClass,
          // The border and the radius of a file card (`AttachmentItemButton`
          // in a bordered container). The box clips the image, so the image
          // fills it to the inner edge of the border.
          // `block`: an inline box adds the line's descender space below it.
          "block overflow-hidden rounded-12 border border-border-01",
          isProcessing && "bg-background-neutral-02",
          onFileClick && !isProcessing && "cursor-pointer hover:opacity-90"
        )}
        label={file.name}
        onClick={
          onFileClick && !isProcessing ? () => onFileClick(file) : undefined
        }
      >
        {uploadProgress !== undefined ? (
          <Section>
            <ProgressRing value={uploadProgress} max={1} />
          </Section>
        ) : isProcessing || !imageUrl ? (
          <div className="h-full w-full flex items-center justify-center">
            <IconLoader className={loaderSize} />
          </div>
        ) : imgError ? (
          <div className="h-full w-full flex items-center justify-center">
            <SvgFileText className={iconSize} />
          </div>
        ) : (
          <img
            src={imageUrl}
            alt={file.name}
            className="h-full w-full object-cover"
            onError={() => setImgError(true)}
          />
        )}
      </FileThumbnail>
    </Removable>
  );
}

export interface FileCardProps {
  file: ProjectFile;
  removeFile?: (fileId: string) => void;
  onFileClick?: (file: ProjectFile) => void;
  compactImages?: boolean;
  /** Shows the remove control during the upload; `removeFile` must cancel it. */
  removableWhileUploading?: boolean;
}
export function FileCard({
  file,
  removeFile,
  onFileClick,
  compactImages = false,
  removableWhileUploading = false,
}: FileCardProps) {
  const t = useTranslations("cards");
  const format = useFormatter();
  const typeLabel = useMemo(() => {
    const name = String(file.name || "");
    const lastDotIndex = name.lastIndexOf(".");
    if (lastDotIndex <= 0 || lastDotIndex === name.length - 1) {
      return "";
    }
    return name.slice(lastDotIndex + 1).toUpperCase();
  }, [file.name]);

  const isImage = useMemo(() => isImageFile(file.name), [file.name]);

  const imageUrl = useMemo(() => {
    if (isImage && file.file_id) {
      return `/api/chat/file/${file.file_id}`;
    }
    return null;
  }, [isImage, file.file_id]);

  const isProcessing = isFilePending(file.status);

  const isUploading = String(file.status) === UserFileStatus.UPLOADING;
  const removable = !isUploading || removableWhileUploading;
  const progress = useUploadProgress(file.id);
  const uploadProgress =
    isUploading && progress !== undefined && progress < 1
      ? progress
      : undefined;

  if (isImage) {
    return (
      <ImageFileCard
        file={file}
        imageUrl={imageUrl}
        removeFile={removeFile}
        onFileClick={onFileClick}
        isProcessing={isProcessing}
        compact={compactImages}
        removable={removable}
        uploadProgress={uploadProgress}
      />
    );
  }

  const description =
    uploadProgress !== undefined
      ? format.number(Math.floor(uploadProgress * 100) / 100, {
          style: "percent",
          maximumFractionDigits: 0,
        })
      : isUploading
        ? t("file.uploading.description")
        : isProcessing
          ? t("file.processing.description")
          : typeLabel;

  return (
    <AttachmentChip
      icon={isProcessing ? IconLoader : SvgFileText}
      title={file.name}
      description={description}
      onOpen={
        onFileClick && !isProcessing ? () => onFileClick(file) : undefined
      }
      onRemove={removeFile && removable ? () => removeFile(file.id) : undefined}
    />
  );
}

interface AttachmentChipProps {
  icon: IconFunctionComponent;
  title: string | RichStr;
  description: string | RichStr;
  /** Without it, the chip is not a control. */
  onOpen?: () => void;
  onRemove?: () => void;
}

/** A composer attachment that is not an image: its icon, name and a short
 * description, such as its type. */
export function AttachmentChip({
  icon,
  title,
  description,
  onOpen,
  onRemove,
}: AttachmentChipProps) {
  return (
    <Removable onRemove={onRemove}>
      <div className="min-w-0 max-w-48">
        <Interactive.Container border size="fit" width="full">
          <AttachmentItemButton
            // A card that cannot open its file is not a control.
            onClick={onOpen}
            icon={icon}
            title={title}
            description={description}
          />
        </Interactive.Container>
      </div>
    </Removable>
  );
}
