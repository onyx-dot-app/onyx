"use client";

import { useTranslations } from "next-intl";
import { useFileDropzone } from "@opal/hooks";
import { toast } from "@opal/layouts";
import { revalidateLibrary } from "@/lib/library/hooks";
import { uploadFile } from "@/lib/library/svc";

/**
 * Uploads into the folder `folderId` (My Library when null): `open` shows the
 * file picker, and `rootProps` makes an element take dropped files. Files
 * upload one at a time, each a new file, with a toast for each outcome.
 */
export function useLibraryUpload(folderId: string | null, disabled = false) {
  const t = useTranslations("library");

  async function upload(files: File[]) {
    const progress = toast.info(t("upload.progress", { count: files.length }), {
      duration: Infinity,
    });
    let uploaded = 0;
    for (const file of files) {
      try {
        await uploadFile(file, folderId);
        uploaded += 1;
      } catch (error) {
        toast.error(
          t("upload.failed", {
            name: file.name,
            detail: error instanceof Error ? error.message : "",
          })
        );
      }
    }
    toast.dismiss(progress);
    if (uploaded > 0) toast.success(t("upload.done", { count: uploaded }));
    await revalidateLibrary();
  }

  const dropzone = useFileDropzone({
    disabled,
    onFiles: (files) => void upload(files),
  });

  return {
    open: dropzone.openFilePicker,
    rootProps: dropzone.rootProps,
    input: dropzone.fileInput,
    dragging: dropzone.isDragActive,
  };
}
