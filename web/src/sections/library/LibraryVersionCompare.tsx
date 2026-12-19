"use client";

import { useTranslations } from "next-intl";
import { Button, Modal, Text, useModal } from "@opal/components";
import { ErrorState, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgHistory } from "@opal/icons";
import {
  useChatFilePreview,
  type ChatFilePreviewState,
} from "@/lib/filePreview/hooks";
import { DiffBody } from "@/lib/timeline/components/bodies/DiffBody";
import { FilePreviewScope } from "@/sections/file-preview/FilePreview";

/** One side of a compare: a version number and its stored file. */
export interface ComparedVersion {
  version: number;
  fileId: string;
}

/** The text of a loaded preview; null when the preview is not text. */
function textOf(preview: ChatFilePreviewState): string | null {
  const { data } = preview;
  if (data?.kind === "markdown" || data?.kind === "code") return data.text;
  return null;
}

interface CompareBodyProps {
  fileName: string;
  older: ComparedVersion;
  newer: ComparedVersion;
}

function CompareBody({ fileName, older, newer }: CompareBodyProps) {
  const t = useTranslations("library.file.versions.compare");
  const before = useChatFilePreview(older.fileId, fileName);
  const after = useChatFilePreview(newer.fileId, fileName);

  if (before.isLoading || after.isLoading)
    return (
      <Section height="auto" className="min-h-40">
        <IconLoader />
      </Section>
    );
  if (before.error || after.error)
    return (
      <ErrorState
        title={t("loadError")}
        action={
          <Button
            prominence="secondary"
            onClick={() => {
              if (before.error) before.retry();
              if (after.error) after.retry();
            }}
          >
            {t("retry")}
          </Button>
        }
      />
    );
  const oldText = textOf(before);
  const newText = textOf(after);
  if (oldText === null || newText === null)
    return (
      <Text as="p" font="main-ui-body" color="text-03">
        {t("notText")}
      </Text>
    );
  if (oldText === newText)
    return (
      <Text as="p" font="main-ui-body" color="text-03">
        {t("same")}
      </Text>
    );
  return (
    <div data-testid="library-version-compare">
      <DiffBody
        title={t("diffTitle", { from: older.version, to: newer.version })}
        oldText={oldText}
        newText={newText}
      />
    </div>
  );
}

interface LibraryVersionCompareProps {
  fileName: string;
  /** The older of the two versions. */
  older: ComparedVersion;
  newer: ComparedVersion;
}

/**
 * The lines that differ between two text versions of a Library file: removed
 * lines from the older version, added lines from the newer one. Render it in
 * a `useCreateModal` Provider.
 */
export default function LibraryVersionCompare({
  fileName,
  older,
  newer,
}: LibraryVersionCompareProps) {
  const t = useTranslations("library.file.versions.compare");
  const modal = useModal();
  return (
    <Modal open={modal.isOpen} onOpenChange={modal.toggle}>
      <Modal.Content width="xl" height="lg">
        <Modal.Header
          icon={SvgHistory}
          title={t("title", { from: older.version, to: newer.version })}
          description={t("description", {
            from: older.version,
            to: newer.version,
          })}
          onClose={() => modal.toggle(false)}
        />
        <Modal.Body padding={2}>
          <FilePreviewScope>
            <CompareBody fileName={fileName} older={older} newer={newer} />
          </FilePreviewScope>
        </Modal.Body>
      </Modal.Content>
    </Modal>
  );
}
