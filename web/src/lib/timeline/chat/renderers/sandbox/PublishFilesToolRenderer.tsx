import { type ComponentProps, useContext, useMemo } from "react";
import { useTranslations } from "next-intl";
import { Tag, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { LineLoader } from "@opal/loaders";
import { SvgFiles } from "@opal/icons";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { escapeMarkdown, markdown } from "@opal/utils";
import {
  PublishFilesToolPacket,
  type PublishedFile,
} from "@/app/app/services/streamingModels";
import { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import {
  SandboxCallContent,
  SandboxCallError,
} from "@/lib/timeline/chat/renderers/sandbox/sandboxCall";
import { PublishedFilesPanelContext } from "@/lib/chat/filesPanel";
import { getFileIcon } from "@/lib/utils";
import { useSandboxCallStatus } from "@/lib/sandbox/hooks";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import {
  readPublishCall,
  useDocumentDraftInPanel,
} from "@/lib/chat/documentDrafts";

type PublishFilesToolRendererProps = ComponentProps<
  MessageRenderer<PublishFilesToolPacket, {}>
>;

interface FileRow {
  label: string;
  path: string;
  /** The stored file, once published. */
  published: PublishedFile | null;
}

/** One publishing call: the files it asked for, then what it published. */
export function PublishFilesToolRenderer({
  packets,
  onComplete,
  renderType,
  stopPacketSeen,
  children,
}: PublishFilesToolRendererProps) {
  const t = useTranslations("chat.messages.timeline");
  const call = useMemo(() => readPublishCall(packets), [packets]);
  const { start, end, written } = call;
  const { isComplete, error, stopped } = useSandboxCallStatus(
    packets,
    end,
    stopPacketSeen,
    onComplete
  );

  // The published files carry the normalized path; until then, the request.
  const rows: FileRow[] = useMemo(
    () =>
      end !== null && end.files.length > 0
        ? end.files.map((file) => ({
            label: publishedFileLabel(file),
            path: file.path,
            published: file,
          }))
        : (
            start?.files ??
            // A document's name or title streams before the start packet
            (written?.name.trim()
              ? [{ path: written.name.trim(), title: null }]
              : written?.title.trim()
                ? [{ path: written.title.trim(), title: written.title.trim() }]
                : [])
          ).map((file) => ({
            label: publishedFileLabel({
              title: file.title,
              name: file.path.split("/").pop() || file.path,
            }),
            path: file.path,
            published: null,
          })),
    [start, end, written]
  );

  // A call for one file names it, unless it ended with nothing published.
  const [onlyRow] =
    rows.length === 1 &&
    (end === null || error !== null || end.files.length > 0)
      ? rows
      : [];
  const phase = !isComplete ? "running" : error !== null ? "failed" : "done";
  const documentAction =
    written !== null ? "write" : (start?.action ?? "publish");
  // A save that found its text saved already makes no new version.
  const unchanged = end !== null && error === null && end.files.length === 0;
  const [unchangedRow] = unchanged && rows.length === 1 ? rows : [];
  const status = stopped
    ? t("sandbox.stopped.status")
    : unchangedRow
      ? markdown(
          t("sandbox.publish.unchanged.named.status", {
            name: escapeMarkdown(stripBidiControls(unchangedRow.label)),
          })
        )
      : unchanged
        ? t("sandbox.publish.unchanged.status")
        : onlyRow
          ? markdown(
              documentAction === "publish"
                ? t("sandbox.publish.named.status", {
                    phase,
                    name: escapeMarkdown(stripBidiControls(onlyRow.label)),
                  })
                : t("sandbox.document.named.status", {
                    action: documentAction,
                    phase,
                    name: escapeMarkdown(stripBidiControls(onlyRow.label)),
                  })
            )
          : documentAction !== "publish"
            ? t("sandbox.document.unnamed.status", {
                action: documentAction,
                phase,
              })
            : error !== null
              ? t("sandbox.publish.failed.status")
              : end !== null
                ? t("sandbox.publish.published.status", {
                    count: end.files.length,
                  })
                : t("header.publishingFiles.label");

  const panel = useContext(PublishedFilesPanelContext);

  useDocumentDraftInPanel(panel, packets, call, isComplete, stopPacketSeen);

  const content = (
    <SandboxCallContent renderType={renderType}>
      <Section alignItems="stretch" gap={1} height="fit">
        {start?.description && (
          <Text as="p" font="secondary-body" color="text-03">
            {start.description}
          </Text>
        )}
        {rows.length > 0 && (
          <Section
            flexDirection="row"
            justifyContent="start"
            height="fit"
            gap={1}
            wrap
          >
            {rows.map((row, index) => {
              const published = row.published;
              return (
                <Tag
                  key={`${row.path}-${index}`}
                  icon={getFileIcon(row.path)}
                  title={stripBidiControls(row.label)}
                  truncate
                  onClick={
                    published && panel
                      ? () => panel.openFile(published)
                      : undefined
                  }
                />
              );
            })}
          </Section>
        )}
        {!isComplete && <LineLoader width="2/3" />}
        {error !== null && <SandboxCallError error={error} />}
      </Section>
    </SandboxCallContent>
  );

  return children([
    {
      icon: SvgFiles,
      status,
      supportsCollapsible: true,
      // Nothing to open until a description, a file or an error arrives.
      content:
        start?.description || rows.length > 0 || error !== null
          ? content
          : null,
    },
  ]);
}
