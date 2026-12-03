"use client";

import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import React, { useRef, useState, useMemo } from "react";
import { InputTypeIn } from "@opal/components";
import { ProjectFile } from "@/lib/projects/providers";
import type { IconProps } from "@opal/types";
import { getFileExtension, isImageExtension } from "@/lib/utils";
import { UserFileStatus } from "@/lib/projects/types";
import { isFilePending } from "@/lib/projects/utils";
import { Modal } from "@opal/components";
import { useModal } from "@opal/components";
import TextSeparator from "@/refresh-components/TextSeparator";
import {
  SvgExternalLink,
  SvgEye,
  SvgFiles,
  SvgFileText,
  SvgImage,
  SvgPlusCircle,
  SvgTrash,
  SvgXCircle,
} from "@opal/icons";
import { Hoverable } from "@opal/core";
import { AttachmentItemButton, Text } from "@opal/components";
import useFilter from "@/hooks/useFilter";
import { Button } from "@opal/components";
import ScrollIndicatorDiv from "@/refresh-components/ScrollIndicatorDiv";
import { timeAgo } from "@opal/time";
import { useLocale, useTranslations } from "next-intl";

function getIcon(
  file: ProjectFile,
  isProcessing: boolean
): React.FunctionComponent<IconProps> {
  if (isProcessing) return IconLoader;
  const ext = getFileExtension(file.name).toLowerCase();
  if (isImageExtension(ext)) return SvgImage;
  return SvgFileText;
}

// Translated labels for the in-progress statuses; the rest fall back to the
// file's own extension or raw status, which are data rather than copy.
interface FileStatusLabels {
  processing: string;
  uploading: string;
  deleting: string;
}

function getDescription(file: ProjectFile, labels: FileStatusLabels): string {
  const s = String(file.status || "");
  const typeLabel = getFileExtension(file.name);
  if (s === UserFileStatus.PROCESSING || s === UserFileStatus.INDEXING)
    return labels.processing;
  if (s === UserFileStatus.UPLOADING) return labels.uploading;
  if (s === UserFileStatus.DELETING) return labels.deleting;
  // SKIPPED files are stored but not indexed, and are ready to use.
  if (s === UserFileStatus.COMPLETED || s === UserFileStatus.SKIPPED)
    return typeLabel;
  return file.status ?? typeLabel;
}

interface FileAttachmentProps {
  file: ProjectFile;
  isSelected: boolean;
  onClick?: () => void;
  onView?: () => void;
  onDelete?: () => void;
}

function FileAttachment({
  file,
  isSelected,
  onClick,
  onView,
  onDelete,
}: FileAttachmentProps) {
  const t = useTranslations("chat.modals.userFiles");
  const locale = useLocale();
  const isProcessing =
    isFilePending(file.status) || file.status === UserFileStatus.DELETING;

  const Icon = getIcon(file, isProcessing);
  const description = getDescription(file, {
    processing: t("fileStatus.processing.label"),
    uploading: t("fileStatus.uploading.label"),
    deleting: t("fileStatus.deleting.label"),
  });
  const rightText = file.last_accessed_at
    ? (timeAgo(file.last_accessed_at, locale) ?? "")
    : "";

  return (
    <Hoverable.Root group="user-file-row">
      <AttachmentItemButton
        prominence="primary"
        onClick={onClick}
        icon={Icon}
        title={file.name}
        description={description}
        state={isSelected ? "selected" : undefined}
        centerChildren={
          rightText ? (
            <Section alignItems="end">
              <Text font="secondary-body" color="text-03" maxLines={1}>
                {rightText}
              </Text>
            </Section>
          ) : undefined
        }
        rightChildren={
          <Hoverable.Item group="user-file-row">
            <Section flexDirection="row" gap={0} padding={1.5}>
              {onView && (
                <Button
                  icon={SvgExternalLink}
                  onClick={onView}
                  prominence="internal"
                  size="sm"
                  tooltip={t("fileRow.viewButton.ariaLabel")}
                />
              )}
              {onDelete && (
                <Button
                  icon={SvgTrash}
                  onClick={onDelete}
                  prominence="internal"
                  size="sm"
                  tooltip={t("fileRow.deleteButton.ariaLabel")}
                />
              )}
            </Section>
          </Hoverable.Item>
        }
      />
    </Hoverable.Root>
  );
}

export interface UserFilesModalProps {
  // Modal content
  title: string;
  description: string;
  recentFiles: ProjectFile[];
  handleUploadChange?: (e: React.ChangeEvent<HTMLInputElement>) => void;
  selectedFileIds?: string[];

  // FileAttachment related
  onView?: (file: ProjectFile) => void;
  onDelete?: (file: ProjectFile) => void;
  onPickRecent?: (file: ProjectFile) => void;
  onUnpickRecent?: (file: ProjectFile) => void;
}

export default function UserFilesModal({
  title,
  description,
  recentFiles,
  handleUploadChange,
  selectedFileIds,

  onView,
  onDelete,
  onPickRecent,
  onUnpickRecent,
}: UserFilesModalProps) {
  const t = useTranslations("chat.modals.userFiles");
  const { isOpen, toggle } = useModal();
  const [selectedIds, setSelectedIds] = useState<Set<string>>(
    () => new Set(selectedFileIds || [])
  );
  const [showOnlySelected, setShowOnlySelected] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const triggerUploadPicker = () => fileInputRef.current?.click();

  const [syncedSelectedFileIds, setSyncedSelectedFileIds] =
    useState(selectedFileIds);
  if (syncedSelectedFileIds !== selectedFileIds) {
    setSyncedSelectedFileIds(selectedFileIds);
    setSelectedIds(new Set(selectedFileIds ?? []));
  }

  const selectedCount = selectedIds.size;

  function handleDeselectAll() {
    selectedIds.forEach((id) => {
      const file = recentFiles.find((f) => f.id === id);
      if (file) {
        onUnpickRecent?.(file);
      }
    });
    setSelectedIds(new Set());
  }

  const files = useMemo(
    () =>
      showOnlySelected
        ? recentFiles.filter((projectFile) => selectedIds.has(projectFile.id))
        : recentFiles,
    [showOnlySelected, recentFiles, selectedIds]
  );

  const { query, setQuery, filtered } = useFilter(files, (file) => file.name);

  return (
    <>
      {/* Hidden file input */}
      {handleUploadChange && (
        <input
          ref={fileInputRef}
          type="file"
          multiple
          className="hidden"
          onChange={handleUploadChange}
        />
      )}

      <Modal open={isOpen} onOpenChange={toggle}>
        <Modal.Content
          width="sm"
          height="lg"
          onOpenAutoFocus={(e) => {
            e.preventDefault();
            searchInputRef.current?.focus();
          }}
          preventAccidentalClose={false}
        >
          <Modal.Header icon={SvgFiles} title={title} description={description}>
            {/* Search bar section */}
            <Section flexDirection="row" gap={2}>
              <InputTypeIn
                ref={searchInputRef}
                placeholder={t("searchInput.placeholder")}
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                icon="search"
                autoComplete="off"
                tabIndex={0}
                onFocus={(e) => {
                  e.target.select();
                }}
              />
              {handleUploadChange && (
                <Button
                  icon={SvgPlusCircle}
                  prominence="internal"
                  onClick={triggerUploadPicker}
                >
                  {t("addFilesButton.label")}
                </Button>
              )}
            </Section>
          </Modal.Header>

          <Modal.Body
            padding={filtered.length === 0 ? 2 : 0}
            gap={2}
            alignItems="center"
          >
            {/* File display section */}
            {filtered.length === 0 ? (
              <Text color="text-03">{t("emptyState.description")}</Text>
            ) : (
              <ScrollIndicatorDiv className="p-1 gap-1 max-h-[70vh]">
                {filtered.map((projectFle) => {
                  const isSelected = selectedIds.has(projectFle.id);
                  return (
                    <FileAttachment
                      key={projectFle.id}
                      file={projectFle}
                      isSelected={isSelected}
                      onClick={
                        onPickRecent
                          ? () => {
                              if (isSelected) {
                                onUnpickRecent?.(projectFle);
                                setSelectedIds((prev) => {
                                  const next = new Set(prev);
                                  next.delete(projectFle.id);
                                  return next;
                                });
                              } else {
                                onPickRecent(projectFle);
                                setSelectedIds((prev) => {
                                  const next = new Set(prev);
                                  next.add(projectFle.id);
                                  return next;
                                });
                              }
                            }
                          : undefined
                      }
                      onView={onView ? () => onView(projectFle) : undefined}
                      onDelete={
                        onDelete ? () => onDelete(projectFle) : undefined
                      }
                    />
                  );
                })}

                {/* File count divider - only show when not searching or filtering */}
                {!query.trim() && !showOnlySelected && (
                  <TextSeparator
                    text={t("fileCount.label", { count: recentFiles.length })}
                  />
                )}
              </ScrollIndicatorDiv>
            )}
          </Modal.Body>

          <Modal.Footer>
            {/* Left side: file count and controls */}
            {onPickRecent && (
              <Section flexDirection="row" justifyContent="start" gap={2}>
                <Text as="p" color="text-03">
                  {t("selectedCount.label", { count: selectedCount })}
                </Text>
                <Button
                  icon={SvgEye}
                  prominence="tertiary"
                  size="sm"
                  onClick={() => setShowOnlySelected(!showOnlySelected)}
                  interaction={showOnlySelected ? "hover" : "rest"}
                />
                <Button
                  disabled={selectedCount === 0}
                  icon={SvgXCircle}
                  prominence="tertiary"
                  size="sm"
                  onClick={handleDeselectAll}
                />
              </Section>
            )}

            {/* Right side: Done button */}
            <Button prominence="secondary" onClick={() => toggle(false)}>
              {t("doneButton.label")}
            </Button>
          </Modal.Footer>
        </Modal.Content>
      </Modal>
    </>
  );
}
