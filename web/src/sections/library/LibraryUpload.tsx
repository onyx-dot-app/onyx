"use client";

import { useTranslations } from "next-intl";
import { useFileDropzone } from "@opal/hooks";
import { toast } from "@opal/layouts";
import { revalidateLibrary } from "@/lib/library/hooks";
import { uploadFile } from "@/lib/library/svc";

/**
 * Uploads into the folder `folderId`, disabled while it is null. Files
 * upload one at a time, each a new file, with a toast for each outcome.
 */
export function useLibraryUpload(folderId: string | null) {
  const t = useTranslations("library.upload");

  async function upload(files: File[]) {
    const progress = toast.info(t("progress", { count: files.length }), {
      duration: Infinity,
    });
    let uploaded = 0;
    for (const file of files) {
      try {
        await uploadFile(file, folderId);
        uploaded += 1;
      } catch (error) {
        toast.error(
          t("failed", {
            name: file.name,
            detail: error instanceof Error ? error.message : "",
          })
        );
      }
    }
    toast.dismiss(progress);
    if (uploaded > 0) toast.success(t("done", { count: uploaded }));
    await revalidateLibrary();
  }

  return useFileDropzone({
    disabled: !folderId,
    onFiles: (files) => void upload(files),
  });
}
