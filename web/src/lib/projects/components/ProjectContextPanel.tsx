"use client";

import { isFixtureId } from "@/lib/dev/fixtureIds";
import { LineLoader } from "@opal/loaders";
import React, { useCallback } from "react";
import { useTranslations } from "next-intl";
import { useDropzone } from "react-dropzone";
import useSWR from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { DEFAULT_CONTEXT_TOKENS } from "@/lib/constants";
import { useProjectsContext } from "@/lib/projects/providers";
import FilePickerPopover from "@/refresh-components/popovers/FilePickerPopover";
import { UserFileStatus, type ProjectFile } from "@/lib/projects/types";
import { MinimalOnyxDocument } from "@/lib/search/types";
import { Button, LineItemButton, Text } from "@opal/components";
import { ContentAction, SettingsLayouts } from "@opal/layouts";
import AddInstructionModal from "@/sections/modals/AddInstructionModal";
import UserFilesModal from "@/sections/modals/UserFilesModal";
import { useCreateModal } from "@opal/components";
import { FileCard } from "@/sections/cards/FileCard";
import { hasNonImageFiles } from "@/lib/utils";
import { cn } from "@opal/utils";
import {
  SvgAddLines,
  SvgFiles,
  SvgFolderOpen,
  SvgPlusCircle,
} from "@opal/icons";

export interface ProjectContextPanelProps {
  projectTokenCount?: number;
  /** The agent a new chat in this project uses; its budget bounds the files. */
  agentId?: number;
  /** Without an LLM provider the backend cannot size the budget. */
  hasAnyProvider: boolean;
  setPresentingDocument?: (document: MinimalOnyxDocument) => void;
}

export default function ProjectContextPanel({
  projectTokenCount = 0,
  agentId,
  hasAnyProvider,
  setPresentingDocument,
}: ProjectContextPanelProps) {
  const t = useTranslations("chat");
  // Mirrors `MaxSelectedDocumentTokens` in chat_backend.py. A failed first
  // fetch leaves no data, so the default applies.
  const { data: agentBudget } = useSWR<{ max_tokens: number }>(
    hasAnyProvider && agentId !== undefined
      ? SWR_KEYS.maxSelectedDocumentTokens(agentId)
      : null,
    errorHandlingFetcher,
    { revalidateOnFocus: false, shouldRetryOnError: false }
  );
  const availableContextTokens =
    agentBudget?.max_tokens ?? DEFAULT_CONTEXT_TOKENS;
  const addInstructionModal = useCreateModal();
  const projectFilesModal = useCreateModal();
  const handleOnView = useCallback(
    (file: ProjectFile) => {
      if (!setPresentingDocument) return;

      const documentForViewer: MinimalOnyxDocument = {
        document_id: `project_file__${file.file_id}`,
        semantic_identifier: file.name,
        file_id: file.file_id,
      };

      setPresentingDocument(documentForViewer);
    },
    [setPresentingDocument]
  );
  const {
    currentProjectDetails: details,
    currentProjectId,
    unlinkFileFromProject,
    linkFileToProject,
    allCurrentProjectFiles,
    isLoadingProjectDetails,
    isProjectDetailsRetained,
    beginUpload,
    projects,
    renameProject,
  } = useProjectsContext();
  const currentProjectDetails =
    details?.project.id === currentProjectId ? details : null;
  const example = isFixtureId(currentProjectId);
  const handleUploadFiles = useCallback(
    async (files: File[]) => {
      if (example || !files || files.length === 0) return;
      beginUpload(Array.from(files), currentProjectId);
    },
    [currentProjectId, beginUpload, example]
  );

  const totalFiles = allCurrentProjectFiles.length;
  const fileCountLabel =
    totalFiles > 100
      ? t("projects.contextPanel.fileCountOverflow.description")
      : t("projects.contextPanel.fileCount.description", {
          count: totalFiles,
        });

  const handleUploadChange = useCallback(
    async (e: React.ChangeEvent<HTMLInputElement>) => {
      const files = e.target.files;
      if (!files || files.length === 0) return;
      await handleUploadFiles(Array.from(files));
      e.target.value = "";
    },
    [handleUploadFiles]
  );

  // Nested dropzone for drag-and-drop within ProjectContextPanel
  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    disabled: example,
    noClick: true,
    noKeyboard: true,
    multiple: true,
    noDragEventsBubbling: true,
    onDrop: (acceptedFiles) => {
      void handleUploadFiles(acceptedFiles);
    },
  });

  const currentProject = projects.find((p) => p.id === currentProjectId);
  const projectName =
    currentProject?.name ||
    currentProjectDetails?.project.name ||
    t("projects.contextPanel.loadingProject.label");

  if (!currentProjectId) return null; // no selection yet

  const displayedFiles = allCurrentProjectFiles.slice(0, 4);
  const shouldCompactImages = hasNonImageFiles(displayedFiles);

  return (
    <>
      <addInstructionModal.Provider>
        <AddInstructionModal />
      </addInstructionModal.Provider>

      <projectFilesModal.Provider>
        <UserFilesModal
          title={t("projects.contextPanel.filesModal.title")}
          description={t("projects.contextPanel.filesModal.description")}
          recentFiles={[...allCurrentProjectFiles]}
          onView={handleOnView}
          handleUploadChange={example ? undefined : handleUploadChange}
          onDelete={
            example
              ? undefined
              : async (file: ProjectFile) => {
                  if (!currentProjectId) return;
                  await unlinkFileFromProject(currentProjectId, file.id);
                }
          }
        />
      </projectFilesModal.Provider>

      {/* As a settings page: the header and the sections have the same 1rem
          at each side. The box is that much wider than the page's column,
          so their content is in line with the input bar. */}
      <div className="w-[calc(var(--app-page-main-content-width)+2rem)] max-w-full mx-auto pb-6">
        <SettingsLayouts.Header
          // A new header per project: a rename still pending for one
          // project must not show its title on the next.
          key={currentProjectId}
          icon={SvgFolderOpen}
          title={projectName}
          editable
          onTitleChange={async (newName) => {
            if (currentProjectId && newName) {
              await renameProject(currentProjectId, newName);
            }
          }}
          divider
          // The page's own space is above the panel.
          topSpace={false}
        />
        <div className="flex flex-col gap-6 px-4 pt-6">
          <ContentAction
            font="main-ui-action"
            title={t("projects.contextPanel.instructions.title")}
            // The project list holds the instructions too, so the line shows
            // while the details load and the section keeps its height.
            description={
              (currentProjectDetails?.project ?? currentProject)
                ?.instructions ||
              t("projects.contextPanel.instructions.emptyDescription")
            }
            descriptionMaxLines={2}
            padding={0}
            center
            rightChildren={
              example ? undefined : (
                <Button
                  prominence="tertiary"
                  icon={SvgAddLines}
                  onClick={() => addInstructionModal.toggle(true)}
                  interaction={
                    addInstructionModal.isOpen ? "active" : undefined
                  }
                  // The editor starts from the details: before they come it
                  // would open empty or with old text, and a save would replace
                  // the instructions.
                  disabled={
                    isProjectDetailsRetained ||
                    (isLoadingProjectDetails && !currentProjectDetails)
                  }
                >
                  {t("projects.contextPanel.setInstructionsButton.label")}
                </Button>
              )
            }
          />

          <div
            className="flex flex-col gap-2 pb-2"
            {...getRootProps({ onClick: (e) => e.stopPropagation() })}
          >
            <ContentAction
              font="main-ui-action"
              title={t("projects.contextPanel.files.title")}
              description={t("projects.contextPanel.files.description")}
              padding={0}
              center
              rightChildren={
                example ? undefined : (
                  <FilePickerPopover
                    trigger={(open) => (
                      <Button
                        icon={SvgPlusCircle}
                        prominence="tertiary"
                        interaction={open ? "active" : undefined}
                      >
                        {t("projects.contextPanel.addFilesButton.label")}
                      </Button>
                    )}
                    onFileClick={handleOnView}
                    onPickRecent={async (file) => {
                      if (file.status === UserFileStatus.UPLOADING) return;
                      if (file.status === UserFileStatus.DELETING) return;
                      if (!currentProjectId) return;
                      if (!linkFileToProject) return;
                      linkFileToProject(currentProjectId, file);
                    }}
                    onUnpickRecent={async (file) => {
                      if (!currentProjectId) return;
                      await unlinkFileFromProject(currentProjectId, file.id);
                    }}
                    handleUploadChange={handleUploadChange}
                    selectedFileIds={(allCurrentProjectFiles || []).map(
                      (f) => f.id
                    )}
                  />
                )
              }
            />

            {/* Hidden input just to satisfy dropzone contract; we rely on FilePicker for clicks */}
            <input {...getInputProps()} />

            {isLoadingProjectDetails && !currentProjectDetails ? (
              // As tall as the empty box and a row of file cards
              <LineLoader height={12} />
            ) : allCurrentProjectFiles.length > 0 ? (
              <>
                <div className="sm:hidden">
                  <LineItemButton
                    font="main-ui-action"
                    title={t("projects.contextPanel.viewFiles.label")}
                    description={fileCountLabel}
                    icon={SvgFiles}
                    width="full"
                    onClick={() => projectFilesModal.toggle(true)}
                  />
                </div>

                <div className="hidden sm:flex gap-1 relative items-center">
                  {allCurrentProjectFiles.slice(0, 4).map((f) => (
                    <FileCard
                      key={f.id}
                      file={f}
                      removeFile={
                        example
                          ? undefined
                          : async (fileId: string) => {
                              if (!currentProjectId) return;
                              await unlinkFileFromProject(
                                currentProjectId,
                                fileId
                              );
                            }
                      }
                      onFileClick={handleOnView}
                      compactImages={shouldCompactImages}
                    />
                  ))}

                  {totalFiles > 4 && (
                    <LineItemButton
                      font="main-ui-action"
                      title={t("projects.contextPanel.viewAll.label")}
                      description={fileCountLabel}
                      rightChildren={
                        <SvgFiles className="h-5 w-5 stroke-text-02" />
                      }
                      onClick={() => projectFilesModal.toggle(true)}
                    />
                  )}
                  {isDragActive && (
                    <div className="pointer-events-none absolute inset-0 rounded-lg border-2 border-dashed border-action-selection-05" />
                  )}
                </div>

                {projectTokenCount > availableContextTokens && (
                  <Text as="p" font="secondary-body" color="text-02">
                    {t("projects.contextPanel.contextExceeded.message")}
                  </Text>
                )}
              </>
            ) : (
              <div
                className={cn(
                  "h-12 rounded-xl border border-dashed flex items-center ps-2",
                  isDragActive
                    ? "bg-action-selection-01 border-action-selection-05 text-action-selection-05"
                    : "border-border-01 text-text-02"
                )}
              >
                <Text as="p" font="secondary-body" color="inherit">
                  {isDragActive
                    ? t("projects.contextPanel.dropFiles.message")
                    : t("projects.contextPanel.emptyFiles.message")}
                </Text>
              </div>
            )}
          </div>
        </div>
      </div>
    </>
  );
}
