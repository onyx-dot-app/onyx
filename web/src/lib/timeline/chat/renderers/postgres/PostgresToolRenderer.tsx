"use client";

import { useMemo } from "react";
import useSWR from "swr";
import { useLocale, useTranslations } from "next-intl";
import {
  PacketType,
  PostgresToolPacket,
  PostgresToolStart,
} from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgServer } from "@opal/icons";
import { OnyxDocument } from "@/lib/search/types";
import { ValidSources } from "@/lib/connectors/types/source";
import { getSourceDisplayName } from "@/lib/connectors/utils";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { HierarchyNodeSearchSummary } from "@/lib/hierarchy/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { SourceInfo } from "@/lib/timeline/components/bodies/SearchChipList";
import { RetrievalBody } from "@/lib/timeline/components/bodies/RetrievalBody";
import { SandboxCallError } from "@/lib/timeline/chat/renderers/sandbox/sandboxCall";
import {
  hasToolError,
  isToolComplete,
} from "@/lib/timeline/chat/message/messageComponents/toolDisplayHelpers";
import {
  isChatHistoryQuery,
  postgresQueryChips,
  postgresQueryFolderId,
} from "./postgresQueryChips";

// A query has a handful of parts; show them all.
const documentToSourceInfo = (doc: OnyxDocument): SourceInfo => ({
  id: doc.document_id,
  title: doc.semantic_identifier || doc.document_id,
  sourceType: doc.source_type,
  sourceUrl: doc.link,
  metadata: { date: doc.updated_at || undefined },
});

function sourceName(source: string): string {
  return getSourceDisplayName(source as ValidSources) ?? source;
}

/**
 * PostgresToolRenderer - Renders knowledge-base metadata query steps as
 * internal search renders its steps (`RetrievalBody`): the query's parts,
 * then the documents read.
 */
export const PostgresToolRenderer: MessageRenderer<PostgresToolPacket, {}> = ({
  packets,
  renderType,
  children,
}) => {
  const t = useTranslations("chat.messages.timeline");
  const locale = useLocale();
  const isComplete = isToolComplete(packets);

  const start = packets.find(
    (packet) => packet.obj.type === PacketType.POSTGRES_TOOL_START
  )?.obj as PostgresToolStart | undefined;
  const titles = isChatHistoryQuery(start?.query ?? {})
    ? "postgres.chatHistory"
    : "postgres";
  const documentPackets = useMemo(
    () =>
      packets.flatMap((packet) =>
        packet.obj.type === PacketType.POSTGRES_TOOL_DOCUMENTS
          ? [packet.obj]
          : []
      ),
    [packets]
  );
  const error = documentPackets.find((packet) => packet.error)?.error ?? null;
  const runningLabel = t(`${titles}.querying.status`);
  const endedLabel =
    error !== null || hasToolError(packets)
      ? t(`${titles}.failed.status`)
      : t(`${titles}.queried.status`);
  const folderId = postgresQueryFolderId(start?.query ?? {});
  // A folder the user cannot access returns 404, and the chip keeps its id.
  const { data: folder } = useSWR<HierarchyNodeSearchSummary>(
    folderId !== null ? SWR_KEYS.hierarchyNode(folderId) : null,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      revalidateIfStale: false,
      shouldRetryOnError: false,
    }
  );
  const chips = postgresQueryChips(
    start?.query ?? {},
    (key, values) => t(`postgres.query.${key}`, values),
    locale,
    sourceName,
    folder?.title
  );
  // A count (or a count grouped by a field) answers with a number.
  const query = start?.query ?? {};
  const listsDocuments =
    !(query.count === true || query.count === "true") && !query.group_by;
  const documents = useMemo(
    () => documentPackets.flatMap((packet) => packet.documents),
    [documentPackets]
  );

  if (renderType === RenderType.HIGHLIGHT) {
    return children([
      {
        icon: null,
        status: null,
        supportsCollapsible: false,
        timelineLayout: "content",
        content: (
          <Text as="p" font="main-ui-body" color="text-02">
            {isComplete ? endedLabel : runningLabel}
          </Text>
        ),
      },
    ]);
  }

  return children([
    {
      icon: SvgServer,
      status: runningLabel,
      doneStatus: endedLabel,
      supportsCollapsible: true,
      timelineLayout: "timeline",
      // The same body as internal search: the query's parts, then the
      // documents read, with a shimmer until they arrive. Nothing to open
      // until the query arrives.
      content:
        chips.length === 0 &&
        documents.length === 0 &&
        error === null ? null : (
          <Section alignItems="stretch" gap={1} height="auto">
            <RetrievalBody
              queries={chips.map((chip) => chip.label)}
              // A count returns a number, not documents: it has no
              // "Documents read" section, so no shimmer and no empty state.
              // A failed query read none either.
              results={
                listsDocuments && error === null
                  ? documents.map(documentToSourceInfo)
                  : null
              }
              isComplete={isComplete}
            />
            {error !== null && <SandboxCallError error={error} />}
          </Section>
        ),
    },
  ]);
};
