"use client";

import { useMemo } from "react";
import useSWR from "swr";
import { useLocale, useTranslations } from "next-intl";
import {
  Packet,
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
  isGroupEndPacket,
  packetsByCall,
} from "@/lib/timeline/chat/packetHelpers";
import {
  combinePostgresQueryChips,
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

function isFailedCall(call: readonly Packet[]): boolean {
  return call.some(
    (packet) =>
      packet.obj.type === PacketType.ERROR ||
      (packet.obj.type === PacketType.POSTGRES_TOOL_DOCUMENTS &&
        packet.obj.error != null)
  );
}

function isListingCall(call: readonly Packet[]): boolean {
  const start = call.find(
    (packet) => packet.obj.type === PacketType.POSTGRES_TOOL_START
  );
  if (!start || start.obj.type !== PacketType.POSTGRES_TOOL_START) {
    return false;
  }
  const query = start.obj.query ?? {};
  return !(query.count === true || query.count === "true") && !query.group_by;
}

/**
 * PostgresToolRenderer - Renders knowledge-base metadata query steps as
 * internal search renders its steps (`RetrievalBody`): the query's parts,
 * then the documents read. Consecutive calls of the same kind can be grouped
 * into one step, sharing common chips and merging returned documents.
 */
export const PostgresToolRenderer: MessageRenderer<PostgresToolPacket, {}> = ({
  packets,
  renderType,
  children,
}) => {
  const t = useTranslations("chat.messages.timeline");
  const locale = useLocale();
  const calls = useMemo(() => packetsByCall(packets), [packets]);
  const isComplete =
    calls.length > 0 && calls.every((call) => call.some(isGroupEndPacket));
  const anyFailed = calls.some(isFailedCall);

  const starts = useMemo(
    () =>
      packets.flatMap((packet) =>
        packet.obj.type === PacketType.POSTGRES_TOOL_START
          ? [packet.obj as PostgresToolStart]
          : []
      ),
    [packets]
  );
  const callCount = Math.max(1, starts.length);
  const titles = isChatHistoryQuery(starts[0]?.query ?? {})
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
  const errors = useMemo(() => {
    const seen = new Set<string>();
    const list: string[] = [];
    for (const packet of documentPackets) {
      if (packet.error && !seen.has(packet.error)) {
        seen.add(packet.error);
        list.push(packet.error);
      }
    }
    return list;
  }, [documentPackets]);
  const runningLabel = t(`${titles}.querying.status`, { count: callCount });
  const endedLabel = anyFailed
    ? t(`${titles}.failed.status`, { count: callCount })
    : t(`${titles}.queried.status`, { count: callCount });

  const folderId = useMemo(() => {
    const ids = new Set<number>();
    for (const start of starts) {
      const id = postgresQueryFolderId(start.query ?? {});
      if (id !== null) ids.add(id);
    }
    return ids.size === 1 ? (Array.from(ids)[0] ?? null) : null;
  }, [starts]);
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
  const chips = useMemo(() => {
    const queries = starts.length > 0 ? starts.map((s) => s.query ?? {}) : [{}];
    return combinePostgresQueryChips(
      queries.map((query) =>
        postgresQueryChips(
          query,
          (key, values) => t(`postgres.query.${key}`, values),
          locale,
          sourceName,
          folderId !== null && postgresQueryFolderId(query) === folderId
            ? folder?.title
            : undefined
        )
      )
    );
  }, [starts, t, locale, folderId, folder?.title]);

  const hasActiveOrSucceededListing = calls.some(
    (call) => isListingCall(call) && !isFailedCall(call)
  );
  const documents = useMemo(() => {
    const seen = new Set<string>();
    const list: OnyxDocument[] = [];
    for (const packet of documentPackets) {
      for (const doc of packet.documents) {
        if (seen.has(doc.document_id)) continue;
        seen.add(doc.document_id);
        list.push(doc);
      }
    }
    return list;
  }, [documentPackets]);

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
        errors.length === 0 ? null : (
          <Section alignItems="stretch" gap={1} height="auto">
            <RetrievalBody
              queries={chips.map((chip) => chip.label)}
              // A count returns a number, not documents: it has no
              // "Documents read" section, so no shimmer and no empty state.
              // A failed query read none either.
              results={
                hasActiveOrSucceededListing
                  ? documents.map(documentToSourceInfo)
                  : null
              }
              isComplete={isComplete}
            />
            {errors.map((err) => (
              <SandboxCallError key={err} error={err} />
            ))}
          </Section>
        ),
    },
  ]);
};
