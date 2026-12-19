"use client";

import { useTranslations } from "next-intl";
import { Button, Dropdown, useCreateModal } from "@opal/components";
import { SvgFolderPlus, SvgPlus, SvgUploadCloud } from "@opal/icons";
import { useFilePicker } from "@opal/hooks";
import { Section } from "@opal/layouts";
import { NewFolderModal } from "@/sections/library/LibraryNameModal";
import { useLibraryUploads } from "@/sections/library/useLibraryUploads";

interface LibraryNewDropdownProps {
  onNewFolder: () => void;
  onUploadFiles: () => void;
  disabled?: boolean;
}

/** The "New" button and its menu: New folder and Upload files. */
export function LibraryNewDropdown({
  onNewFolder,
  onUploadFiles,
  disabled = false,
}: LibraryNewDropdownProps) {
  const t = useTranslations("library.folder");
  const tUpload = useTranslations("library.upload");
  return (
    <Dropdown align="end" disabled={disabled}>
      <Dropdown.Trigger asChild>
        <Button icon={SvgPlus} data-testid="library-new" disabled={disabled}>
          {t("new")}
        </Button>
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("new")}
        items={[
          {
            kind: "action",
            id: "new-folder",
            title: t("newFolder"),
            icon: SvgFolderPlus,
            onSelect: onNewFolder,
          },
          {
            kind: "action",
            id: "upload-files",
            title: tUpload("inputLabel"),
            icon: SvgUploadCloud,
            onSelect: onUploadFiles,
          },
        ]}
      />
    </Dropdown>
  );
}

interface LibraryNewActionsOptions {
  /** Also report a file drag anywhere over the page, for a drop target. */
  trackPageDrag?: boolean;
}

/**
 * What the New menu does in a folder: upload files and make a folder. Render
 * `menu` where the menu goes and `hidden` once, for the file input and the
 * folder dialog. `folderId` is null while the folder loads.
 */
export function useLibraryNewActions(
  folderId: string | null,
  { trackPageDrag = false }: LibraryNewActionsOptions = {}
) {
  const tUpload = useTranslations("library.upload");
  const newFolderModal = useCreateModal();
  const uploads = useLibraryUploads();
  const uploadFiles = (files: File[]) => {
    if (folderId && files.length > 0) uploads.upload(folderId, files);
  };
  const filePicker = useFilePicker({
    onFiles: uploadFiles,
    inputLabel: tUpload("inputLabel"),
    disabled: folderId === null,
    trackPageDrag,
  });
  const openNewFolder = () => newFolderModal.toggle(true);
  const menu = (
    <LibraryNewDropdown
      disabled={folderId === null}
      onNewFolder={openNewFolder}
      onUploadFiles={filePicker.openFilePicker}
    />
  );
  const hidden = folderId ? (
    <>
      {filePicker.fileInput}
      <newFolderModal.Provider>
        <NewFolderModal parentId={folderId} />
      </newFolderModal.Provider>
    </>
  ) : null;
  return { uploadFiles, filePicker, openNewFolder, menu, hidden };
}

interface LibraryNewMenuProps {
  /** The folder that new folders and uploads go into; null while it loads. */
  folderId: string | null;
}

/** The New menu with its own folder dialog and file picker. */
export default function LibraryNewMenu({ folderId }: LibraryNewMenuProps) {
  const { menu, hidden } = useLibraryNewActions(folderId);
  // One flex child, so the hidden input and dialog take no place in a row.
  return (
    <Section width="auto" height="auto" gap={0}>
      {menu}
      {hidden}
    </Section>
  );
}
