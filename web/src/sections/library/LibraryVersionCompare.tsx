"use client";

import { useMemo } from "react";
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
import {
  collapseUnchanged,
  computeDiff,
  countDiffLines,
} from "@/lib/timeline/components/bodies/diffLines";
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

// Each line is a mounted row. The limit is for each kind of line, so a large
// rewrite shows both its removed and its added lines.
const MAX_SHOWN_LINES = 2000;

interface TextCompareProps {
  title: string;
  oldText: string;
  newText: string;
}

/** The lines that differ, to `MAX_SHOWN_LINES`; the counts are of the whole
 * change. */
function TextCompare({ title, oldText, newText }: TextCompareProps) {
  const t = useTranslations("library.file.versions.compare");
  const tDiff = useTranslations("chat.toolCards.diff");
  const { lines, counts, cut } = useMemo(() => {
    const all = collapseUnchanged(computeDiff(oldText, newText), (count) =>
      tDiff("unchangedLines.label", { count })
    );
    const seen = { added: 0, removed: 0, unchanged: 0, header: 0 };
    const shown = all.filter(({ type }) => ++seen[type] <= MAX_SHOWN_LINES);
    return {
      lines: shown,
      counts: countDiffLines(all),
      cut: shown.length < all.length,
    };
  }, [oldText, newText, tDiff]);
  return (
    <div data-testid="library-version-compare">
      <DiffBody
        title={title}
        copyText={newText}
        lines={lines}
        counts={counts}
      />
      {cut && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("truncated", { count: MAX_SHOWN_LINES })}
        </Text>
      )}
    </div>
  );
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
    <TextCompare
      title={t("diffTitle", { from: older.version, to: newer.version })}
      oldText={oldText}
      newText={newText}
    />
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
