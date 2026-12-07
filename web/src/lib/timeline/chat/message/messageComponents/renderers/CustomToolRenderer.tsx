import React, { useEffect, useMemo } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  PacketType,
  CustomToolPacket,
  CustomToolStart,
  CustomToolArgs,
  CustomToolDelta,
  CustomToolErrorInfo,
  CustomToolProgress,
  CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
  Packet,
  SectionEnd,
  ToolResultFile,
} from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import {
  Button,
  CodePanel,
  ProgressBar,
  ShadowDiv,
  Text,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { downloadFile } from "@/lib/download";
import { openExternalLink } from "@/lib/search/utils";
import { SvgDownload, SvgExternalLink } from "@opal/icons";
import IntegrationLink from "@/lib/timeline/chat/message/messageComponents/IntegrationLink";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { codeSpan, escapeMarkdown, markdown } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { useCodeLines } from "@/lib/timeline/components/bodies/useCodeLines";
import {
  flatFields,
  isEcho,
  isEmptyPayload,
  toolOutput,
  type ToolField,
} from "@/lib/timeline/chat/toolPayload";
import { approvalStoppedCall } from "@/lib/chat/toolApprovals";
import {
  connectTarget,
  readToolQuestions,
  saysConnected,
} from "@/lib/chat/toolQuestions";
import { useToolIntegration } from "@/lib/integrations/hooks";
import { integrationLogo, isMcpToolName } from "@/lib/integrations/registry";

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

  // The server's latest progress notification of a running MCP call. A
  // request for the user's input starts a new round of the call, so progress
  // from before the latest request is old.
  const progressIndex = packets.findLastIndex(
    (p) => p.obj.type === PacketType.CUSTOM_TOOL_PROGRESS
  );
  // The call's question packets come in the same group as its own.
  const callPackets: readonly Packet[] = packets;
  const requestIndex = callPackets.findLastIndex(
    (p) => p.obj.type === PacketType.TOOL_QUESTION_REQUEST
  );
  const progress =
    progressIndex > requestIndex ? (packets[progressIndex]?.obj ?? null) : null;

  const toolName = toolStart?.display_name || fallbackToolName;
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
  const qualifiedName = toolStart?.tool_name ?? latestDelta?.tool_name;

  // A call that waited for the user to connect its integration: the name
  // asked for, and how the wait ended (null while it is open).
  let connectName: string | null = null;
  let connected: boolean | null = null;
  for (const entry of readToolQuestions(packets).entries) {
    const target = connectTarget(entry.request);
    if (target === null) continue;
    connectName = target.name;
    connected =
      entry.resolution === null
        ? null
        : saysConnected(entry.resolution.answers);
    break;
  }

  const isRunning = Boolean(toolStart && !toolEnd);
  const isComplete = Boolean(toolStart && toolEnd);
  const notRun = approvalStoppedCall(packets);

  return {
    toolName,
    toolId,
    integrationId,
    qualifiedName,
    connectName,
    connected,
    toolArgs,
    responseType,
    data,
    fileIds,
    files,
    error,
    isRunning,
    isComplete,
    notRun,
    progress:
      progress?.type === PacketType.CUSTOM_TOOL_PROGRESS ? progress : null,
  };
}

interface ToolProgressProps {
  progress: CustomToolProgress;
}

/** The server's progress of a running call: a bar when it knows the total,
 * and its message, or the count. */
function ToolProgress({ progress }: ToolProgressProps) {
  const t = useTranslations("chat.messages.customTool");
  const format = useFormatter();
  const total = progress.total ?? null;
  const done = format.number(progress.progress);
  const label =
    progress.message ||
    (total !== null
      ? t("progress.ofTotal", { progress: done, total: format.number(total) })
      : t("progress.count", { progress: done }));
  return (
    <Section alignItems="stretch" gap={1} height="fit">
      {total !== null && (
        // The label keeps the server's numbers; the bar stays in its range.
        <ProgressBar
          value={Math.min(Math.max(progress.progress, 0), Math.max(total, 0))}
          max={Math.max(total, 0)}
        />
      )}
      <Text
        as="p"
        font="secondary-body"
        color="text-03"
        wordWrap="wrap-anywhere"
        aria-live="polite"
      >
        {label}
      </Text>
    </Section>
  );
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

interface ToolFilesProps {
  fileIds: string[];
  files: ToolResultFile[] | null;
}

/** The files of a result: an image shows inline, and each file can open or
 * download. A file with a known name shows that name. */
function ToolFiles({ fileIds, files }: ToolFilesProps) {
  const t = useTranslations("chat.messages");
  const byId = new Map((files ?? []).map((file) => [file.file_id, file]));
  return (
    <Section alignItems="stretch" gap={0.5} height="fit">
      {fileIds.map((fid, idx) => {
        const file = byId.get(fid);
        const label =
          file?.name ?? t("customTool.fileItem.label", { index: idx + 1 });
        return (
          <Section key={fid} alignItems="start" gap={0.5} height="fit">
            <Section
              flexDirection="row"
              justifyContent="start"
              gap={2}
              height="fit"
            >
              <Text
                font="secondary-body"
                color="text-03"
                wordWrap="whitespace-nowrap"
              >
                {label}
              </Text>
              {/* Open and Download, 2px apart and 0.5rem from the label. */}
              <Section flexDirection="row" width="fit" height="fit" gap={0.5}>
                <Button
                  prominence="secondary"
                  size="xs"
                  icon={SvgExternalLink}
                  onClick={() => openExternalLink(buildImgUrl(fid))}
                >
                  {t("customTool.openFileLink.label")}
                </Button>
                <Button
                  prominence="secondary"
                  size="xs"
                  icon={SvgDownload}
                  onClick={() => downloadFile("", { url: buildImgUrl(fid) })}
                >
                  {t("customTool.downloadFileLink.label")}
                </Button>
              </Section>
            </Section>
            {file && INLINE_IMAGE_TYPES.has(file.mime_type.toLowerCase()) && (
              <img
                src={buildImgUrl(fid)}
                alt={label}
                loading="lazy"
                className="h-auto max-h-64 w-auto max-w-full rounded-08 object-contain"
              />
            )}
          </Section>
        );
      })}
    </Section>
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
  const {
    toolName,
    toolId,
    integrationId,
    qualifiedName,
    connectName,
    connected,
    toolArgs,
    responseType,
    data: rawData,
    fileIds,
    files,
    error,
    isRunning,
    isComplete,
    notRun,
    progress,
  } = constructCustomToolState(packets, t("customTool.fallbackName.label"));
  const toolFailed = responseType === CUSTOM_TOOL_ERROR_RESPONSE_TYPE;
  const fromMcp = qualifiedName !== undefined && isMcpToolName(qualifiedName);
  const data = useMemo(
    () => (fromMcp ? toolOutput(rawData, toolFailed) : rawData),
    [rawData, toolFailed, fromMcp]
  );

  useEffect(() => {
    if (isComplete) {
      onComplete();
    }
  }, [isComplete, onComplete]);

  // A call of an integration shows the integration's logo. A custom
  // integration has none, so it keeps the tool icon.
  const { integration } = useToolIntegration(toolId, integrationId);
  const logo = integration && integrationLogo(integration.preset_id);
  const icon = logo ?? STEP_ICONS.tool;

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
  // The titles of a call that waited for the user to connect.
  const connectStatus = useMemo(() => {
    if (connectName === null) return null;
    const name = `**${escapeMarkdown(stripBidiControls(connectName))}**`;
    return {
      waiting: markdown(t("toolConnect.step.waiting", { name })),
      ended:
        connected === null
          ? null
          : markdown(
              connected
                ? t("toolConnect.step.connected", { name })
                : t("toolConnect.step.notConnected", { name })
            ),
    };
  }, [connectName, connected, t]);
  const doneStatus = useMemo(() => {
    if (!isComplete) return null;
    if (notRun)
      return markdown(t("customTool.blockedStatus.text", { toolName: named }));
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
    if (responseType === "image")
      return markdown(t("customTool.imagesStatus.text", { toolName: named }));
    if (responseType === "csv")
      return markdown(t("customTool.fileStatus.text", { toolName: named }));
    return markdown(t("customTool.completedStatus.text", { toolName: named }));
  }, [named, responseType, error, isComplete, notRun, t]);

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
  const hasFiles = !error && !!fileIds && fileIds.length > 0;
  const argFields = useMemo(() => flatFields(toolArgs), [toolArgs]);
  const dataFields = useMemo(() => flatFields(data), [data]);
  const showArgs = !isEmptyPayload(toolArgs);
  // A response that only repeats the arguments adds nothing.
  const hasResult =
    !isEmptyPayload(data) || (data !== null && typeof data === "object");
  const showData = hasResult && !isEcho(dataFields, argFields);
  // The response shows once it arrives, and as "waiting" while the tool runs.
  const showResponse = !!error || hasFiles || showData || isRunning;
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
      showArgs || error || hasFiles || showData || (isRunning && progress) ? (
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
          {showResponse && (
            <>
              <CodePanel.Header
                title={t("customTool.responseBlock.label")}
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
                  {hasFiles && (
                    <CodePanel.Content>
                      <ToolFiles fileIds={fileIds ?? []} files={files} />
                    </CodePanel.Content>
                  )}
                </>
              ) : hasFiles || showData ? (
                <>
                  {hasFiles && (
                    <CodePanel.Content>
                      <ToolFiles fileIds={fileIds ?? []} files={files} />
                    </CodePanel.Content>
                  )}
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
              ) : isRunning && progress ? (
                <CodePanel.Content>
                  <ToolProgress progress={progress} />
                </CodePanel.Content>
              ) : (
                // The response is still awaited.
                <CodePanel.Output loading />
              )}
            </>
          )}
        </CodePanel>
      ) : null,
    [
      showArgs,
      argFields,
      dataFields,
      showData,
      toolArgsJson,
      dataJson,
      argsLines,
      dataLines,
      showResponse,
      hasFiles,
      data,
      fileIds,
      files,
      error,
      toolFailed,
      isRunning,
      progress,
      t,
    ]
  );

  // An MCP call links to its integration's page, where the user sees what
  // the server offers and manages its connection.
  const linked =
    fromMcp && integration && integrationName !== null ? (
      <Section alignItems="stretch" gap={1} height="fit">
        {content}
        <Section alignItems="start" height="fit">
          <IntegrationLink
            integrationId={integration.id}
            name={integrationName}
          />
        </Section>
      </Section>
    ) : (
      content
    );

  // The call waited for the user to connect: its title says how that ended,
  // and it has no body, since the result only tells the model to go on.
  if (connectStatus !== null) {
    return children([
      {
        icon,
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
        icon,
        status,
        doneStatus,
        supportsCollapsible: false,
        surfaceBackground: "error" as const,
        content: linked,
      },
    ]);
  }

  // FULL mode
  if (renderType === RenderType.FULL) {
    return children([
      {
        icon,
        status,
        doneStatus,
        supportsCollapsible: true,
        content: linked,
      },
    ]);
  }

  // COMPACT mode: wrap in fading container
  return children([
    {
      icon,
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
