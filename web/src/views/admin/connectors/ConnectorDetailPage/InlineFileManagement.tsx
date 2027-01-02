"use client";

import { IconLoader } from "@opal/loaders";
import { useEffect, useState, useRef } from "react";
import { useTranslations } from "next-intl";
import { Button, Pagination, Text } from "@opal/components";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { InputCheckbox } from "@opal/components";
import {
  updateConnectorFiles,
  CONNECTOR_FILES_PAGE_SIZE,
  type ConnectorFilesResponse,
} from "@/lib/fileConnector";
import { SWR_KEYS } from "@/lib/swr-keys";
import { toast } from "@opal/layouts";
import useSWR, { mutate } from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { Modal } from "@opal/components";
import {
  SvgCheck,
  SvgEdit,
  SvgFolderPlus,
  SvgPlusCircle,
  SvgX,
} from "@opal/icons";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { ValidSources } from "@/lib/connectors/types/source";
import { usePlaygroundCaps } from "@/lib/playground/hooks";
import PlaygroundCapsNotice from "@/lib/playground/PlaygroundCapsNotice";
import { timestampToReadableDate } from "@/lib/dateUtils";
import { usePlaygroundRefusalToast } from "@/lib/playground-sales/hooks";

interface InlineFileManagementProps {
  connectorId: number;
  onRefresh: () => void;
}

export default function InlineFileManagement({
  connectorId,
  onRefresh,
}: InlineFileManagementProps) {
  const t = useTranslations("admin.connector");
  const showRefusal = usePlaygroundRefusalToast();
  const formatBytes = useFormatBytes();
  const [isEditing, setIsEditing] = useState(false);
  const [selectedFilesToRemove, setSelectedFilesToRemove] = useState<
    Set<string>
  >(new Set());
  const [filesToAdd, setFilesToAdd] = useState<File[]>([]);
  const [isSaving, setIsSaving] = useState(false);
  const [showSaveConfirm, setShowSaveConfirm] = useState(false);
  const [page, setPage] = useState(1);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const { caps } = usePlaygroundCaps();

  const {
    data: filesResponse,
    isLoading,
    error,
  } = useSWR<ConnectorFilesResponse>(
    SWR_KEYS.connectorFiles(connectorId, page - 1, CONNECTOR_FILES_PAGE_SIZE),
    errorHandlingFetcher,
    // No refreshInterval: the file list only changes through this component's
    // own save flow, which revalidates every page explicitly. keepPreviousData
    // holds the open page in place while the next one loads.
    { keepPreviousData: true }
  );

  // One page of the connector's files. Removals and additions are tracked by
  // id across pages, so they survive paging and only land on save.
  const files = filesResponse?.files || [];
  const totalFilesOnServer = filesResponse?.total_items ?? 0;
  const totalPages = Math.max(
    1,
    Math.ceil(totalFilesOnServer / CONNECTOR_FILES_PAGE_SIZE)
  );

  useEffect(() => {
    if (page > totalPages) setPage(totalPages);
  }, [page, totalPages]);

  const handleFileSelect = (event: React.ChangeEvent<HTMLInputElement>) => {
    const selectedFiles = event.target.files;
    if (!selectedFiles || selectedFiles.length === 0) return;

    // Copied now: resetting the input below empties this live FileList
    // before the updater runs.
    const picked = Array.from(selectedFiles);
    setFilesToAdd((prev) => [...prev, ...picked]);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
  };

  const handleRemoveNewFile = (index: number) => {
    setFilesToAdd((prev) => prev.filter((_, i) => i !== index));
  };

  const toggleFileForRemoval = (fileId: string) => {
    setSelectedFilesToRemove((prev) => {
      const newSet = new Set(prev);
      if (newSet.has(fileId)) {
        newSet.delete(fileId);
      } else {
        newSet.add(fileId);
      }
      return newSet;
    });
  };

  const handleSaveClick = () => {
    // Validate that we won't remove all files
    const remainingFiles = totalFilesOnServer - selectedFilesToRemove.size;

    if (remainingFiles === 0 && filesToAdd.length === 0) {
      toast.error(t("fileManagement.toasts.cannotRemoveAllFiles"));
      return;
    }

    setShowSaveConfirm(true);
  };

  // A removal or addition shifts the pages after it, so every cached page of
  // this connector's file list is refreshed, not just the open one.
  const refreshFileList = () =>
    mutate(
      (cached) =>
        typeof cached === "string" &&
        cached.startsWith(SWR_KEYS.connectorFilesPrefix(connectorId))
    );

  const handleConfirmSave = async () => {
    setShowSaveConfirm(false);
    setIsSaving(true);
    let addedCount = 0;
    try {
      await updateConnectorFiles(
        connectorId,
        Array.from(selectedFilesToRemove),
        filesToAdd,
        (added) => {
          // Saved changes leave the draft, so a retry after a later request
          // fails does not send them again.
          addedCount += added.length;
          const saved = new Set(added);
          setFilesToAdd((prev) => prev.filter((file) => !saved.has(file)));
          setSelectedFilesToRemove(
            (prev) =>
              new Set(
                Array.from(prev).filter((id) => !selectedFilesToRemove.has(id))
              )
          );
        }
      );

      toast.success(t("fileManagement.toasts.filesUpdated"));

      setIsEditing(false);
      setSelectedFilesToRemove(new Set());
      setFilesToAdd([]);

      await refreshFileList();
      onRefresh();
    } catch (error) {
      if (addedCount > 0) {
        void refreshFileList();
        onRefresh();
      }
      if (showRefusal(error)) return;
      const detail =
        error instanceof Error
          ? error.message
          : t("fileManagement.toasts.updateFailed");
      toast.error(
        addedCount > 0
          ? t("fileManagement.toasts.partlyUpdated", {
              added: addedCount,
              total: filesToAdd.length,
              detail,
            })
          : detail
      );
    } finally {
      setIsSaving(false);
    }
  };

  const handleCancel = () => {
    setIsEditing(false);
    setSelectedFilesToRemove(new Set());
    setFilesToAdd([]);
  };

  if (isLoading && filesResponse === undefined) {
    return (
      <div className="flex justify-center py-12">
        <IconLoader className="h-6 w-6" />
      </div>
    );
  }

  if (error) {
    return (
      <Text as="p" color="status-error-05">
        {t("fileManagement.loadError", { message: error.message })}
      </Text>
    );
  }

  const totalFiles =
    totalFilesOnServer - selectedFilesToRemove.size + filesToAdd.length;

  return (
    <>
      {isEditing && (
        <PlaygroundCapsNotice
          caps={{ connector_file_mb: caps.connector_file_mb }}
          source={ValidSources.File}
        />
      )}
      <div className="flex justify-between items-center mb-4">
        <Text as="p" font="main-ui-body" color="text-05">
          {t("fileManagement.header.title", { count: totalFiles })}
        </Text>
        <div className="flex gap-2">
          {!isEditing ? (
            <Button
              prominence="secondary"
              onClick={() => setIsEditing(true)}
              icon={SvgEdit}
              data-testid="file-manager-edit"
            >
              {t("fileManagement.editButton.label")}
            </Button>
          ) : (
            <>
              <Button
                disabled={isSaving}
                prominence="secondary"
                onClick={handleCancel}
                icon={SvgX}
              >
                {t("fileManagement.cancelButton.label")}
              </Button>
              <Button
                disabled={
                  isSaving ||
                  (selectedFilesToRemove.size === 0 && filesToAdd.length === 0)
                }
                onClick={handleSaveClick}
                icon={SvgCheck}
              >
                {isSaving
                  ? t("fileManagement.saveButton.saving")
                  : t("fileManagement.saveButton.label")}
              </Button>
            </>
          )}
        </div>
      </div>

      {totalFilesOnServer === 0 && filesToAdd.length === 0 ? (
        <div className="py-8">
          <Text
            as="p"
            font="main-ui-muted"
            color="text-05"
            textPosition="text-center"
          >
            {t("fileManagement.empty.description")}
          </Text>
        </div>
      ) : (
        <div className="border rounded-lg overflow-hidden mb-4">
          <div className="max-h-[400px] overflow-y-auto">
            <Table>
              <TableHeader className="sticky top-0 bg-background z-10">
                <TableRow>
                  {isEditing && <TableHead className="w-12"></TableHead>}
                  <TableHead>{t("fileManagement.columns.fileName")}</TableHead>
                  <TableHead>{t("fileManagement.columns.size")}</TableHead>
                  <TableHead>
                    {t("fileManagement.columns.uploadDate")}
                  </TableHead>
                  {isEditing && <TableHead className="w-12"></TableHead>}
                </TableRow>
              </TableHeader>
              <TableBody>
                {files.map((file) => {
                  const isMarkedForRemoval = selectedFilesToRemove.has(
                    file.file_id
                  );
                  return (
                    <TableRow
                      key={file.file_id}
                      className={
                        isMarkedForRemoval
                          ? "bg-red-100 dark:bg-red-900/20"
                          : ""
                      }
                    >
                      {isEditing && (
                        <TableCell>
                          <InputCheckbox
                            checked={isMarkedForRemoval}
                            onCheckedChange={() =>
                              toggleFileForRemoval(file.file_id)
                            }
                          />
                        </TableCell>
                      )}
                      <TableCell className="font-medium">
                        <span
                          className={
                            isMarkedForRemoval ? "line-through opacity-60" : ""
                          }
                        >
                          {file.file_name}
                        </span>
                        {isMarkedForRemoval && (
                          <span className="ms-2 text-xs font-semibold text-red-600 dark:text-red-400">
                            {t("fileManagement.removingBadge.label")}
                          </span>
                        )}
                      </TableCell>
                      <TableCell
                        className={
                          isMarkedForRemoval ? "line-through opacity-60" : ""
                        }
                      >
                        {file.file_size === null
                          ? t("fileManagement.unknownSize")
                          : formatBytes(file.file_size)}
                      </TableCell>
                      <TableCell
                        className={
                          isMarkedForRemoval ? "line-through opacity-60" : ""
                        }
                      >
                        {file.upload_date
                          ? timestampToReadableDate(file.upload_date)
                          : "-"}
                      </TableCell>
                      {isEditing && <TableCell></TableCell>}
                    </TableRow>
                  );
                })}

                {filesToAdd.map((file, index) => (
                  <TableRow
                    key={`new-${index}`}
                    className="bg-green-50 dark:bg-green-900/10"
                  >
                    {isEditing && (
                      <TableCell>
                        <Button
                          icon={SvgX}
                          variant="danger"
                          prominence="tertiary"
                          size="sm"
                          onClick={() => handleRemoveNewFile(index)}
                          tooltip={t("fileManagement.removeFileButton.tooltip")}
                          title={t("fileManagement.removeFileButton.tooltip")}
                        />
                      </TableCell>
                    )}
                    <TableCell className="font-medium">
                      {file.name}
                      <Text as="p" font="figure-small-value" color="text-05">
                        {t("fileManagement.newBadge.label")}
                      </Text>
                    </TableCell>
                    <TableCell>{formatBytes(file.size)}</TableCell>
                    <TableCell>-</TableCell>
                    {isEditing && <TableCell></TableCell>}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        </div>
      )}

      {totalFilesOnServer > CONNECTOR_FILES_PAGE_SIZE && (
        <Pagination
          variant="count"
          currentPage={page}
          totalPages={totalPages}
          pageSize={CONNECTOR_FILES_PAGE_SIZE}
          totalItems={totalFilesOnServer}
          onChange={setPage}
          units={t("fileManagement.units", { count: totalFilesOnServer })}
          size="sm"
        />
      )}

      {/* Add Files Button (only in edit mode) */}
      {isEditing && (
        <div className="mt-4">
          <input
            ref={fileInputRef}
            type="file"
            multiple
            onChange={handleFileSelect}
            className="hidden"
            id={`file-upload-${connectorId}`}
          />
          <Button
            disabled={isSaving}
            prominence="secondary"
            onClick={() => fileInputRef.current?.click()}
            icon={SvgPlusCircle}
          >
            {t("fileManagement.addFilesButton.label")}
          </Button>
        </div>
      )}

      <Modal open={showSaveConfirm} onOpenChange={setShowSaveConfirm}>
        <Modal.Content width="sm">
          <Modal.Header
            icon={SvgFolderPlus}
            title={t("fileManagement.confirmModal.title")}
            description={t("fileManagement.confirmModal.description")}
          />

          <Modal.Body>
            {selectedFilesToRemove.size > 0 && (
              <div className="p-3 bg-red-50 dark:bg-red-900/10 rounded-md">
                <Text as="p" font="main-ui-action" color="status-error-05">
                  {t("fileManagement.confirmModal.removeSummary", {
                    count: selectedFilesToRemove.size,
                  })}
                </Text>
                <div className="mt-1">
                  <Text as="p" font="secondary-body" color="status-error-05">
                    {t("fileManagement.confirmModal.removeDetails")}
                  </Text>
                </div>
              </div>
            )}

            {filesToAdd.length > 0 && (
              <div className="p-3 bg-green-50 dark:bg-green-900/10 rounded-md">
                <Text as="p" font="main-ui-action" color="status-success-05">
                  {t("fileManagement.confirmModal.addSummary", {
                    count: filesToAdd.length,
                  })}
                </Text>
                <div className="mt-1">
                  <Text as="p" font="secondary-body" color="status-success-05">
                    {t("fileManagement.confirmModal.addDetails")}
                  </Text>
                </div>
              </div>
            )}
          </Modal.Body>

          <Modal.Footer>
            <Button
              disabled={isSaving}
              prominence="secondary"
              onClick={() => setShowSaveConfirm(false)}
            >
              {t("fileManagement.cancelButton.label")}
            </Button>
            <Button disabled={isSaving} onClick={handleConfirmSave}>
              {isSaving
                ? t("fileManagement.saveButton.saving")
                : t("fileManagement.confirmModal.confirmButton.label")}
            </Button>
          </Modal.Footer>
        </Modal.Content>
      </Modal>
    </>
  );
}
