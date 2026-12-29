import type {
  CustomToolErrorInfo,
  CustomToolStart,
  ToolResultFile,
} from "@onyx-ai/shared/api";
import React, { useEffect, useMemo } from "react";
import { useTranslations } from "next-intl";
import {
  PacketType,
  CustomToolPacket,
  CustomToolArgs,
  CustomToolDelta,
  CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
  SectionEnd,
} from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { Button, CodePanel, ShadowDiv, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { downloadFile } from "@/lib/download";
import { openExternalLink } from "@/lib/search/utils";
import { SvgDownload, SvgExternalLink } from "@opal/icons";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { codeSpan, escapeMarkdown, markdown } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { useCodeLines } from "@/lib/timeline/components/bodies/useCodeLines";
import {
  flatFields,
  isEcho,
  isEmptyPayload,
  omittedMedia,
  toolOutput,
  type ToolField,
} from "@/lib/timeline/chat/toolPayload";
import {
  connectTarget,
  isOffer,
  readToolQuestions,
  saysConnected,
  type ToolQuestionEntry,
} from "@/lib/chat/toolQuestions";
import {
  QuestionRecordLines,
  useQuestionRecord,
} from "@/lib/timeline/chat/renderers/question/QuestionRecord";
import { useToolIntegration } from "@/lib/integrations/hooks";
import { filesSavedToLibrary } from "@/lib/library/savedToLibrary";

function constructCustomToolState(
  packets: CustomToolPacket[],
  fallbackToolName: string
) {
  const toolStart = packets.find(
    (p) => p.obj.type === PacketType.CUSTOM_TOOL_START
  )?.obj as CustomToolStart | null;
  const toolDeltas = packets
    .filter((p) => p.obj.type === PacketType.CUSTOM_TOOL_DELTA)
    .map((p) => p.obj as CustomToolDelta);
  const toolEnd = packets.find(
    (p) =>
      p.obj.type === PacketType.SECTION_END || p.obj.type === PacketType.ERROR
  )?.obj as SectionEnd | null;

  const toolName = toolStart?.display_name || fallbackToolName;
  const toolKey = toolStart?.tool_name ?? null;
  const toolArgsPacket = packets.find(
    (p) => p.obj.type === PacketType.CUSTOM_TOOL_ARGS
  )?.obj as CustomToolArgs | null;
  const toolArgs = toolArgsPacket?.tool_args ?? null;
  const latestDelta = toolDeltas[toolDeltas.length - 1] || null;
  const responseType = latestDelta?.response_type || null;
  const data = latestDelta?.data;
  const fileIds = latestDelta?.file_ids || null;
  const files = latestDelta?.files || null;
  const error = latestDelta?.error || null;
  const toolId = toolStart?.tool_id ?? latestDelta?.tool_id ?? null;
  const integrationId = latestDelta?.integration_id ?? null;
  const fromMcp = latestDelta?.integration_kind === "mcp";

  let connectName: string | null = null;
  let connectNeedsAdmin = false;
  let connected: boolean | null = null;
  for (const entry of readToolQuestions(packets).entries) {
    const target = connectTarget(entry.request);
    if (target === null) continue;
    connectName = target.name;
    connectNeedsAdmin = target.needs_admin ?? false;
    connected =
      entry.resolution === null
        ? null
        : saysConnected(entry.resolution.answers);
    break;
  }

  const isRunning = Boolean(toolStart && !toolEnd);
  const isComplete = Boolean(toolStart && toolEnd);

  return {
    toolName,
    toolKey,
    toolId,
    integrationId,
    fromMcp,
    connectName,
    connectNeedsAdmin,
    connected,
    toolArgs,
    responseType,
    data,
    fileIds,
    files,
    error,
    isRunning,
    isComplete,
  };
}

interface ToolFieldsProps {
  fields: ToolField[];
}

function ToolFields({ fields }: ToolFieldsProps) {
  return (
    <Section
      alignItems="stretch"
      gap={1}
      height="fit"
      className="whitespace-pre-wrap"
    >
      {fields.map(([key, value]) => (
        <Section
          key={key}
          flexDirection="row"
          justifyContent="start"
          alignItems="start"
          gap={2}
          height="fit"
        >
          <Text font="secondary-mono" color="text-03" wordWrap="wrap-anywhere">
            {`${key}:`}
          </Text>
          <Text font="secondary-mono" color="text-04" wordWrap="wrap-anywhere">
            {String(value)}
          </Text>
        </Section>
      ))}
    </Section>
  );
}

// The image types that the file endpoint serves inline
// (backend/onyx/file_store/serving.py:INLINE_SAFE_IMAGE_MIME_TYPES).
const INLINE_IMAGE_TYPES = new Set([
  "image/png",
  "image/jpg",
  "image/jpeg",
  "image/gif",
  "image/webp",
]);

interface ToolFile {
  fileId: string;
  /** The file's name, or a numbered label when the result did not name it. */
  label: string;
  image: boolean;
}

function toolFiles(
  fileIds: string[] | null,
  files: ToolResultFile[] | null,
  numberedLabel: (index: number) => string
): ToolFile[] {
  const byId = new Map((files ?? []).map((file) => [file.file_id, file]));
  return (fileIds ?? []).map((fileId, idx) => {
    const file = byId.get(fileId);
    return {
      fileId,
      label: file?.name ?? numberedLabel(idx + 1),
      image: !!file && INLINE_IMAGE_TYPES.has(file.mime_type.toLowerCase()),
    };
  });
}

interface ToolFileActionsProps {
  file: ToolFile;
  /** `2xs` fits the panel's title row; `xs` is for a row of the file list. */
  size: "2xs" | "xs";
}

/** A file's name, then Open and Download. A long name is cut, so the
 * buttons always stay in view. */
function ToolFileActions({ file, size }: ToolFileActionsProps) {
  const t = useTranslations("chat.messages");
  const url = buildImgUrl(file.fileId);
  const openLabel = t("customTool.openFileLink.label");
  const downloadLabel = t("customTool.downloadFileLink.label");
  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      width="full"
      height="fit"
      gap={size === "xs" ? 2 : 1}
    >
      {/* A zero width keeps the name out of the row's minimum width. */}
      <Section
        flexDirection="row"
        justifyContent={size === "2xs" ? "end" : "start"}
        width={0}
        grow={1}
        height="fit"
      >
        <Text
          font="secondary-body"
          color="text-03"
          maxLines={1}
          overflowTooltip
        >
          {file.label}
        </Text>
      </Section>
      <Section flexDirection="row" width="fit" height="fit" gap={0.5}>
        <Button
          prominence="tertiary"
          size={size}
          icon={SvgExternalLink}
          tooltip={openLabel}
          aria-label={openLabel}
          onClick={() => openExternalLink(url)}
        />
        <Button
          prominence="tertiary"
          size={size}
          icon={SvgDownload}
          tooltip={downloadLabel}
          aria-label={downloadLabel}
          onClick={() => downloadFile("", { url })}
        />
      </Section>
    </Section>
  );
}

/** One form of the call and how it ended. A call can ask again after an
 * answer, so each form has its own outcome. */
function FormRecord({ entry }: { entry: ToolQuestionEntry }) {
  const t = useTranslations("chat.messages");
  const entries = useMemo(() => [entry], [entry]);
  const record = useQuestionRecord(entries);
  return (
    <>
      <CodePanel.Header
        title={
          record.doneStatus ??
          t("toolQuestion.step.name", { count: record.lines.length })
        }
      />
      <CodePanel.Content>
        <QuestionRecordLines lines={record.lines} />
      </CodePanel.Content>
    </>
  );
}

/** One line that names the media blocks the backend did not save. */
function OmittedMedia({ notes }: { notes: string[] }) {
  const t = useTranslations("chat.messages");
  return (
    <CodePanel.Content>
      <Text as="p" font="secondary-body" color="text-03">
        {t("customTool.omittedFiles.text", {
          count: notes.length,
          notes: notes.join("; "),
        })}
      </Text>
    </CodePanel.Content>
  );
}

function ToolImage({ file }: { file: ToolFile }) {
  return (
    <img
      src={buildImgUrl(file.fileId)}
      alt={file.label}
      loading="lazy"
      className="h-auto max-h-64 w-auto max-w-full rounded-08 object-contain"
    />
  );
}

/** The files of a result under the Response title. One file's controls sit
 * in the title row, so only its image, if any, shows here. Several files
 * show as a list, each image under its own row. */
function ToolFiles({ files }: { files: ToolFile[] }) {
  const [only] = files;
  if (files.length === 1 && only) {
    return only.image ? (
      <CodePanel.Content>
        <ToolImage file={only} />
      </CodePanel.Content>
    ) : null;
  }
  return (
    <CodePanel.Content>
      <Section alignItems="stretch" gap={0.5} height="fit">
        {files.map((file) => (
          <Section key={file.fileId} alignItems="start" gap={0.5} height="fit">
            <ToolFileActions file={file} size="xs" />
            {file.image && <ToolImage file={file} />}
          </Section>
        ))}
      </Section>
    </CodePanel.Content>
  );
}

export const CustomToolRenderer: MessageRenderer<CustomToolPacket, {}> = ({
  packets,
  onComplete,
  renderType,
  children,
}) => {
  const t = useTranslations("chat.messages");
  const tApproval = useTranslations("common.approvalCard");
  // Only MCP forms belong in the tool details. Offers appear in the dock.
  const formEntries = useMemo(
    () =>
      readToolQuestions(packets).entries.filter(
        (entry) => !isOffer(entry.request)
      ),
    [packets]
  );
  const hasForm = formEntries.length > 0;
  const {
    toolName,
    toolKey,
    toolId,
    integrationId,
    fromMcp,
    connectName,
    connectNeedsAdmin,
    connected,
    toolArgs,
    responseType,
    data: rawData,
    fileIds,
    files,
    error,
    isRunning,
    isComplete,
  } = constructCustomToolState(packets, t("customTool.fallbackName.label"));
  const toolFailed = responseType === CUSTOM_TOOL_ERROR_RESPONSE_TYPE;
  // An MCP tool's payload wraps its output; another tool's payload is the
  // output itself.
  const data = useMemo(
    () => (fromMcp ? toolOutput(rawData, toolFailed) : rawData),
    [rawData, toolFailed, fromMcp]
  );
  const omitted = useMemo(
    () => (fromMcp ? omittedMedia(rawData, toolFailed) : []),
    [rawData, toolFailed, fromMcp]
  );
  const hasOmitted = omitted.length > 0;

  useEffect(() => {
    if (isComplete) {
      onComplete();
    }
  }, [isComplete, onComplete]);

  const { integration } = useToolIntegration(toolId, integrationId);

  // The title names the tool and its integration. A tool with no known
  // integration shows its name as a code span. Tools and integrations choose
  // these names, so they show without bidi controls.
  const integrationName =
    stripBidiControls(integration?.name ?? "").trim() || null;
  const named = useMemo(() => {
    const name = stripBidiControls(toolName);
    return integrationName === null
      ? codeSpan(name)
      : tApproval("headline.singleAction", {
          action: escapeMarkdown(name),
          app: `**${escapeMarkdown(integrationName)}**`,
        });
  }, [toolName, integrationName, tApproval]);
  // A stopped step keeps the running title. A done or failed one says how it
  // ended, the tool's own errors included.
  const status = markdown(
    t("customTool.runningStatus.text", { toolName: named })
  );
  const connectStatus = useMemo(() => {
    if (connectName === null) return null;
    const name = `**${escapeMarkdown(stripBidiControls(connectName))}**`;
    return {
      waiting: markdown(
        t(
          connectNeedsAdmin
            ? "toolConnect.step.adminWaiting"
            : "toolConnect.step.waiting",
          { name }
        )
      ),
      ended:
        connected === null
          ? null
          : markdown(
              connected
                ? t(
                    connectNeedsAdmin
                      ? "toolConnect.step.adminConnected"
                      : "toolConnect.step.connected",
                    { name }
                  )
                : t("toolConnect.step.notConnected", { name })
            ),
    };
  }, [connectName, connectNeedsAdmin, connected, t]);
  const doneStatus = useMemo(() => {
    if (!isComplete) return null;
    if (error) {
      if (error.is_unreachable)
        return markdown(
          t("customTool.unreachableStatus.text", { toolName: named })
        );
      if (error.status_code === null)
        return markdown(
          error.is_auth_error
            ? t("customTool.callFailedStatus.text", { toolName: named })
            : t("customTool.blockedStatus.text", { toolName: named })
        );
      return markdown(
        error.is_auth_error
          ? t("customTool.authFailedStatus.text", {
              toolName: named,
              statusCode: error.status_code,
            })
          : t("customTool.failedStatus.text", {
              toolName: named,
              statusCode: error.status_code,
            })
      );
    }
    if (responseType === CUSTOM_TOOL_ERROR_RESPONSE_TYPE)
      return markdown(
        t("customTool.callFailedStatus.text", { toolName: named })
      );
    const saved = filesSavedToLibrary(toolKey, rawData);
    if (saved.length > 0)
      return markdown(
        t("customTool.savedToLibraryStatus.text", {
          count: saved.length,
          name: `**${escapeMarkdown(stripBidiControls(saved[0]!.name))}**`,
        })
      );
    if (responseType === "image")
      return markdown(t("customTool.imagesStatus.text", { toolName: named }));
    if (responseType === "csv")
      return markdown(t("customTool.fileStatus.text", { toolName: named }));
    return markdown(t("customTool.completedStatus.text", { toolName: named }));
  }, [named, responseType, error, isComplete, toolKey, rawData, t]);

  const toolArgsJson = useMemo(
    () => (toolArgs ? JSON.stringify(toolArgs, null, 2) : ""),
    [toolArgs]
  );
  const dataJson = useMemo(
    () =>
      data !== undefined && data !== null && typeof data === "object"
        ? JSON.stringify(data, null, 2)
        : null,
    [data]
  );
  const resultFiles = useMemo(
    () =>
      error
        ? []
        : toolFiles(fileIds, files, (index) =>
            t("customTool.fileItem.label", { index })
          ),
    [error, fileIds, files, t]
  );
  const hasFiles = resultFiles.length > 0;
  const onlyFile = resultFiles.length === 1 ? resultFiles[0] : undefined;
  const argFields = useMemo(() => flatFields(toolArgs), [toolArgs]);
  const dataFields = useMemo(() => flatFields(data), [data]);
  const showArgs = !isEmptyPayload(toolArgs);
  // A response that only repeats the arguments adds nothing.
  const hasResult =
    !isEmptyPayload(data) || (data !== null && typeof data === "object");
  const showData = hasResult && !isEcho(dataFields, argFields);
  const showResponse =
    !!error || hasFiles || hasOmitted || showData || isRunning;
  // Fields show as a list; only JSON shown as lines loads the highlighter.
  const argsLines = useCodeLines(toolArgsJson, argFields ? undefined : "json");
  const dataLines = useCodeLines(
    dataJson ?? "",
    dataFields ? undefined : "json"
  );

  const content = useMemo(
    () =>
      // One panel: the request, then the response (waiting, files, JSON,
      // text or the tool's error), each under its own title row. Nothing to
      // open until the request or a response arrives.
      showArgs || hasForm || error || hasFiles || hasOmitted || showData ? (
        <CodePanel>
          {showArgs && (
            <>
              <CodePanel.Header
                title={t("customTool.requestBlock.label")}
                copyText={toolArgsJson}
              />
              {argFields ? (
                <CodePanel.Content>
                  <ToolFields fields={argFields} />
                </CodePanel.Content>
              ) : (
                <CodePanel.Lines lineNumbers lines={argsLines} />
              )}
            </>
          )}
          {formEntries.map((entry) => (
            <FormRecord key={entry.request.question_request_id} entry={entry} />
          ))}
          {showResponse && (
            <>
              <CodePanel.Header
                title={t("customTool.responseBlock.label")}
                rightChildren={
                  onlyFile && <ToolFileActions file={onlyFile} size="2xs" />
                }
                copyText={
                  error || !showData ? undefined : (dataJson ?? String(data))
                }
              />
              {error ? (
                <CodePanel.Output error>{error.message}</CodePanel.Output>
              ) : toolFailed && typeof data === "string" ? (
                <>
                  <CodePanel.Output error>{data}</CodePanel.Output>
                  {/* A failed MCP call can still return saved files. */}
                  {hasFiles && <ToolFiles files={resultFiles} />}
                  {hasOmitted && <OmittedMedia notes={omitted} />}
                </>
              ) : hasFiles || hasOmitted || showData ? (
                <>
                  {hasFiles && <ToolFiles files={resultFiles} />}
                  {hasOmitted && <OmittedMedia notes={omitted} />}
                  {showData &&
                    (dataFields ? (
                      <CodePanel.Content>
                        <ToolFields fields={dataFields} />
                      </CodePanel.Content>
                    ) : dataJson ? (
                      <CodePanel.Lines lineNumbers lines={dataLines} />
                    ) : (
                      <CodePanel.Output>{String(data)}</CodePanel.Output>
                    ))}
                </>
              ) : (
                <CodePanel.Output loading />
              )}
            </>
          )}
        </CodePanel>
      ) : null,
    [
      showArgs,
      hasForm,
      formEntries,
      argFields,
      dataFields,
      showData,
      toolArgsJson,
      dataJson,
      argsLines,
      dataLines,
      showResponse,
      hasFiles,
      resultFiles,
      hasOmitted,
      omitted,
      onlyFile,
      data,
      error,
      toolFailed,
      isRunning,
      t,
    ]
  );

  // The call waited for the user to connect: its title says how that ended,
  // and it has no body, since the result only tells the model to go on.
  if (connectStatus !== null) {
    return children([
      {
        icon: STEP_ICONS.tool,
        status: connectStatus.waiting,
        doneStatus: connectStatus.ended,
        supportsCollapsible: false,
        content: null,
      },
    ]);
  }

  // Blocked, unreachable, or auth error: always render FULL with error surface
  if (error && (error.status_code === null || error.is_auth_error)) {
    return children([
      {
        icon: STEP_ICONS.tool,
        status,
        doneStatus,
        supportsCollapsible: false,
        surfaceBackground: "error" as const,
        content,
      },
    ]);
  }

  if (renderType === RenderType.FULL) {
    return children([
      {
        icon: STEP_ICONS.tool,
        status,
        doneStatus,
        supportsCollapsible: true,
        content,
      },
    ]);
  }

  return children([
    {
      icon: STEP_ICONS.tool,
      status,
      doneStatus,
      supportsCollapsible: true,
      content: content && (
        <ShadowDiv
          shadowDirection="bottom-only"
          variant="mask"
          shadowHeight={8}
          className="max-h-24 overflow-hidden"
        >
          {content}
        </ShadowDiv>
      ),
    },
  ]);
};

export default CustomToolRenderer;
