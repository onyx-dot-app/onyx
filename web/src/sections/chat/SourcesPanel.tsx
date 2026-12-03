"use client";

import { memo, useMemo, useState, type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  LineItemButton,
  SelectButton,
  Text,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgClock, SvgFileText, SvgFilter, SvgX } from "@opal/icons";
import { getTimeFilterDate, timeAgo, type TimeFilter } from "@opal/time";
import { cn } from "@opal/utils";
import { getCitations } from "@/app/app/services/packetUtils";
import { answerPlainText } from "@/lib/chatFind/match";
import {
  useChatSessionStore,
  useCurrentMessageTree,
  useCurrentSourcesFilters,
  useSelectedNodeForDocDisplay,
} from "@/app/app/stores/useChatSessionStore";
import type { MinimalOnyxDocument, OnyxDocument } from "@/lib/search/types";
import { ValidSources } from "@/lib/connectors/types/source";
import { getSourceMetadata } from "@/lib/connectors/utils";
import { openDocument } from "@/lib/search/utils";
import { documentIcon, isWebResult } from "@/refresh-components/WebResultIcon";

const UPDATED_OPTIONS: TimeFilter[] = ["day", "week", "month", "year"];

// The connector a document came from; web results count as one
function documentSource(document: OnyxDocument): ValidSources {
  return isWebResult(document) ? ValidSources.Web : document.source_type;
}

// Up to three of the connector's metadata entries, as the connector names them
const SHOWN_METADATA = 3;

function documentMetadata(document: OnyxDocument): string[] {
  return Object.entries(document.metadata)
    .slice(0, SHOWN_METADATA)
    .map(([key, value]) => `${key}: ${[value].flat().join(", ")}`);
}

function documentOrigin(document: OnyxDocument): string {
  if (isWebResult(document) && URL.canParse(document.link))
    return new URL(document.link).hostname.replace(/^www\./, "");
  return getSourceMetadata(documentSource(document)).displayName;
}

// The search's matched passages, else the blurb, as plain text: indexed text
// is often markdown, so its syntax goes
function documentExcerpt(document: OnyxDocument): string {
  const passages = document.match_highlights.filter((passage) =>
    passage.trim()
  );
  return answerPlainText(
    passages.length > 0
      ? passages.map((passage) => passage.replace(/<\/?hi>/g, "")).join(" … ")
      : document.blurb
  );
}

interface SourceRowProps {
  document: OnyxDocument;
  excerpt: string;
  onPresent: (document: MinimalOnyxDocument) => void;
}

// Memoized: the panel renders again as answers stream
const SourceRow = memo(function SourceRow({
  document,
  excerpt,
  onPresent,
}: SourceRowProps) {
  const locale = useLocale();
  const details = [
    documentOrigin(document),
    timeAgo(document.updated_at, locale),
    ...documentMetadata(document),
  ]
    .filter((part) => part)
    .join(" · ");
  return (
    <LineItemButton
      icon={documentIcon(document)}
      title={document.semantic_identifier || document.document_id}
      titleMaxLines={2}
      // Plain text, so an address or URL in it is no link inside the button
      description={excerpt ? `${details}\n${excerpt}` : details}
      descriptionMaxLines={3}
      onClick={() => openDocument(document, onPresent)}
    />
  );
});

interface SourcesSectionProps {
  title: string;
  children: ReactNode;
}

function SourcesSection({ title, children }: SourcesSectionProps) {
  return (
    <Section gap={0.25} alignItems="stretch" height="auto">
      <div className="px-2 pt-1">
        <Text as="p" font="secondary-action" color="text-03">
          {title}
        </Text>
      </div>
      {children}
    </Section>
  );
}

interface SourcesPanelProps {
  setPresentingDocument: (document: MinimalOnyxDocument) => void;
  // The element ID that the toolbar's Sources button controls, where no
  // panel tab carries it
  id?: string;
  // Without it, the panel's host draws its frame and close button
  onClose?: () => void;
}

/**
 * The sources of the answer that the store selects: the documents it cites,
 * in the order it cites them, the other documents it found, and the files
 * attached to its question. A document opens its link, or a preview.
 */
export const SourcesPanel = memo(function SourcesPanel({
  setPresentingDocument,
  id,
  onClose,
}: SourcesPanelProps) {
  const t = useTranslations("chat.sourcesPanel");
  const nodeId = useSelectedNodeForDocDisplay();
  const tree = useCurrentMessageTree();
  const answer = nodeId === null ? undefined : tree?.get(nodeId);
  const packetCount = answer?.packets.length;

  const { cited, others, excerpts } = useMemo(() => {
    const byId = new Map(
      (answer?.documents ?? []).map((d) => [d.document_id, d])
    );
    const citedIds = new Set(
      getCitations(answer?.packets ?? []).map((c) => c.document_id)
    );
    return {
      cited: [...citedIds].flatMap((id) => {
        const document = byId.get(id);
        return document ? [document] : [];
      }),
      others: [...byId.values()].filter((d) => !citedIds.has(d.document_id)),
      // Shown in each row and searched: one markdown parse per document
      excerpts: new Map(
        [...byId.values()].map((d) => [d.document_id, documentExcerpt(d)])
      ),
    };
    // Packets stream into the same array, so their count marks a change
  }, [answer?.documents, answer?.packets, packetCount]);

  const filters = useCurrentSourcesFilters();
  const dispatch = useChatSessionStore.getState().updateCurrentRightPanel;
  const search = filters.search.trim().toLocaleLowerCase();
  const time = filters.updated;
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [timeOpen, setTimeOpen] = useState(false);
  const available = useMemo(
    () => [...new Set([...cited, ...others].map(documentSource))],
    [cited, others]
  );
  // Only this answer's connectors filter it
  const sources = new Set<string>(
    filters.connectors.filter((connector) =>
      available.some((source) => source === connector)
    )
  );
  const [onlySource] = available.filter((source) => sources.has(source));
  const singleSource = sources.size === 1 ? onlySource : undefined;
  const cutoff = time ? getTimeFilterDate(time) : null;
  const shows = (document: OnyxDocument) =>
    (sources.size === 0 || sources.has(documentSource(document))) &&
    (cutoff === null ||
      (document.updated_at !== null &&
        new Date(document.updated_at) >= cutoff)) &&
    (!search ||
      [
        document.semantic_identifier ?? "",
        documentOrigin(document),
        excerpts.get(document.document_id) ?? "",
        ...documentMetadata(document),
      ].some((text) => text.toLocaleLowerCase().includes(search)));
  const shownCited = cited.filter(shows);
  const shownOthers = others.filter(shows);

  if (!answer || !tree) return null;
  const question =
    answer.parentNodeId === null ? undefined : tree.get(answer.parentNodeId);
  const attached = (question?.files ?? []).filter(
    (file) =>
      file.user_file_id !== null &&
      sources.size === 0 &&
      time === null &&
      (!search || (file.name ?? "").toLocaleLowerCase().includes(search))
  );
  const filtering = search !== "" || sources.size > 0 || time !== null;

  const row = (document: OnyxDocument) => (
    <SourceRow
      key={document.document_id}
      document={document}
      excerpt={excerpts.get(document.document_id) ?? ""}
      onPresent={setPresentingDocument}
    />
  );
  return (
    <div
      id={id}
      className={cn(
        "h-full w-full overflow-y-auto",
        onClose && "bg-background-neutral-00 border-s"
      )}
    >
      <Section gap={1} alignItems="stretch" height="auto" padding={2}>
        {onClose && (
          <Section
            flexDirection="row"
            justifyContent="between"
            alignItems="center"
            height="auto"
          >
            <Text as="p" font="main-ui-action" color="text-04">
              {t("title")}
            </Text>
            <Button
              icon={SvgX}
              prominence="tertiary"
              size="sm"
              tooltip={t("closeButton.tooltip")}
              aria-label={t("closeButton.tooltip")}
              onClick={onClose}
            />
          </Section>
        )}
        {available.length > 0 && (
          <Section
            flexDirection="row"
            justifyContent="start"
            gap={0.5}
            height="auto"
          >
            <Dropdown open={sourcesOpen} onOpenChange={setSourcesOpen}>
              <Dropdown.Trigger asChild>
                <SelectButton
                  variant="select-filter"
                  chevron
                  size="md"
                  icon={
                    singleSource
                      ? getSourceMetadata(singleSource).icon
                      : SvgFilter
                  }
                  state={sources.size > 0 ? "selected" : "empty"}
                  onClear={() =>
                    dispatch({ type: "setSourcesConnectors", connectors: [] })
                  }
                >
                  {sources.size === 0
                    ? t("sourceFilter.all")
                    : singleSource
                      ? getSourceMetadata(singleSource).displayName
                      : t("sourceFilter.count", { count: sources.size })}
                </SelectButton>
              </Dropdown.Trigger>
              <Dropdown.Data
                label={t("sourceFilter.all")}
                values={sources}
                onSelect={(option) => {
                  const next = new Set(sources);
                  if (!next.delete(option.value)) next.add(option.value);
                  dispatch({
                    type: "setSourcesConnectors",
                    connectors: [...next],
                  });
                }}
                items={available.map((source) => ({
                  kind: "option",
                  value: source,
                  icon: getSourceMetadata(source).icon,
                  title: getSourceMetadata(source).displayName,
                }))}
              />
            </Dropdown>
            <Dropdown open={timeOpen} onOpenChange={setTimeOpen}>
              <Dropdown.Trigger asChild>
                <SelectButton
                  variant="select-filter"
                  chevron
                  size="md"
                  icon={SvgClock}
                  state={time ? "selected" : "empty"}
                  onClear={() =>
                    dispatch({ type: "setSourcesUpdated", updated: null })
                  }
                >
                  {t(`timeFilter.${time ?? "all"}`)}
                </SelectButton>
              </Dropdown.Trigger>
              <Dropdown.Data
                label={t("timeFilter.all")}
                value={time ?? ""}
                onSelect={(option) =>
                  dispatch({
                    type: "setSourcesUpdated",
                    updated:
                      UPDATED_OPTIONS.find((o) => o === option.value) ?? null,
                  })
                }
                items={UPDATED_OPTIONS.map((option) => ({
                  kind: "option",
                  value: option,
                  icon: SvgClock,
                  title: t(`timeFilter.${option}`),
                }))}
              />
            </Dropdown>
          </Section>
        )}
        {shownCited.length > 0 && (
          <SourcesSection title={t("cited")}>
            {shownCited.map(row)}
          </SourcesSection>
        )}
        {shownOthers.length > 0 && (
          <SourcesSection
            title={shownCited.length > 0 ? t("alsoFound") : t("found")}
          >
            {shownOthers.map(row)}
          </SourcesSection>
        )}
        {filtering &&
          shownCited.length + shownOthers.length + attached.length === 0 && (
            <div className="px-2 py-4">
              <Text as="p" font="secondary-body" color="text-03">
                {t("noMatch")}
              </Text>
            </div>
          )}
        {attached.length > 0 && (
          <SourcesSection title={t("attachedFiles")}>
            {attached.map((file) => (
              <LineItemButton
                key={file.id}
                icon={SvgFileText}
                title={file.name || file.id}
                titleMaxLines={2}
                onClick={() =>
                  setPresentingDocument({
                    document_id: file.id,
                    semantic_identifier: file.name ?? null,
                  })
                }
              />
            ))}
          </SourcesSection>
        )}
      </Section>
    </div>
  );
});
