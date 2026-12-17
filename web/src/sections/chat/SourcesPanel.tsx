"use client";

import {
  createContext,
  memo,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from "react";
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
import {
  useChatSessionStore,
  useCurrentMessageTree,
  useCurrentSourcesFilters,
  useSelectedNodeForDocDisplay,
  useSourcesShown,
} from "@/app/app/stores/useChatSessionStore";
import type { MinimalOnyxDocument, OnyxDocument } from "@/lib/search/types";
import type { Message } from "@/app/app/types";
import {
  RIGHT_PANEL_SOURCES_TAB,
  showsSources,
  type ChatRightPanelAction,
  type ChatRightPanelState,
} from "@/lib/chat/rightPanel";
import type { RichStr } from "@opal/types";
import { ValidSources } from "@/lib/connectors/types/source";
import { getSourceMetadata } from "@/lib/connectors/utils";
import { getDocumentSourceTypes, openDocument } from "@/lib/search/utils";
import { documentIcon, isWebResult } from "@/refresh-components/WebResultIcon";

const UPDATED_OPTIONS: TimeFilter[] = ["day", "week", "month", "year"];

// The connectors a document came from; web results count as one
function documentSources(document: OnyxDocument): ValidSources[] {
  return isWebResult(document)
    ? [ValidSources.Web]
    : getDocumentSourceTypes(document);
}

const SHOWN_METADATA = 3;

function documentMetadata(document: OnyxDocument): string[] {
  return Object.entries(document.metadata)
    .slice(0, SHOWN_METADATA)
    .map(([key, value]) => `${key}: ${[value].flat().join(", ")}`);
}

function documentTitle(document: OnyxDocument): string {
  return document.semantic_identifier || document.document_id;
}

function documentOrigin(document: OnyxDocument): string {
  if (isWebResult(document) && URL.canParse(document.link))
    return new URL(document.link).hostname.replace(/^www\./, "");
  return getSourceMetadata(
    isWebResult(document) ? ValidSources.Web : document.source_type
  ).displayName;
}

function documentDetails(document: OnyxDocument, locale: string): string {
  return [
    documentOrigin(document),
    timeAgo(document.updated_at, locale),
    ...documentMetadata(document),
  ]
    .filter((part) => part)
    .join(" · ");
}

interface SourceRowProps {
  document: OnyxDocument;
  // The details line, which the search matches too
  details: string | RichStr;
  onPresent: (document: MinimalOnyxDocument) => void;
}

const SourceRow = memo(function SourceRow({
  document,
  details,
  onPresent,
}: SourceRowProps) {
  return (
    <LineItemButton
      icon={documentIcon(document)}
      title={documentTitle(document)}
      titleMaxLines={2}
      // Plain text, so an address or URL in it is no link inside the button
      description={details}
      onClick={() => openDocument(document, onPresent)}
    />
  );
});

interface SourcesSectionProps {
  // Without it, the rows stand alone
  title?: string | RichStr;
  children: ReactNode;
}

function SourcesSection({ title, children }: SourcesSectionProps) {
  return (
    <Section gap={0.25} alignItems="stretch" height="auto">
      {/* A section title; it starts on the rows' icon edge. */}
      {title !== undefined && (
        <div className="px-2.5 pt-2">
          <Text as="p" font="heading-section" color="text-03">
            {title}
          </Text>
        </div>
      )}
      {children}
    </Section>
  );
}

/**
 * The Sources of a chat that has no chat store entry, such as a shared chat:
 * its messages, the answer whose sources show, and its own right panel.
 * Without it, the Sources button and panel use the open chat in the store.
 */
export interface SourcesSelection {
  tree: Map<number, Message> | null;
  nodeId: number | null;
  panel: ChatRightPanelState;
  dispatch: (action: ChatRightPanelAction) => void;
  selectNode: (nodeId: number) => void;
}

export const SourcesSelectionContext = createContext<SourcesSelection | null>(
  null
);

/** The answer whose sources show, its chat's messages and the panel's
 * filters, from the selection that the page provides or else the store. */
function useSources() {
  const selection = useContext(SourcesSelectionContext);
  const storeNodeId = useSelectedNodeForDocDisplay();
  const storeTree = useCurrentMessageTree();
  const storeFilters = useCurrentSourcesFilters();
  const storeShown = useSourcesShown();
  if (!selection)
    return {
      nodeId: storeNodeId,
      tree: storeTree,
      filters: storeFilters,
      shown: storeShown,
      dispatch: useChatSessionStore.getState().updateCurrentRightPanel,
      selectNode:
        useChatSessionStore.getState().updateCurrentSelectedNodeForDocDisplay,
    };
  return {
    nodeId: selection.nodeId,
    tree: selection.tree ?? undefined,
    filters: {
      search: selection.panel.sourcesSearch,
      connectors: selection.panel.sourcesConnectors,
      updated: selection.panel.sourcesUpdated,
    },
    shown: showsSources(selection.panel),
    dispatch: selection.dispatch,
    selectNode: selection.selectNode,
  };
}

/** The Sources button's state and actions for one answer. It reads only the
 * selected answer and whether the panel shows: a button that read the
 * message tree would render again on each streamed packet of another answer. */
export function useSourcesToggle(nodeId: number) {
  const selection = useContext(SourcesSelectionContext);
  const storeNodeId = useSelectedNodeForDocDisplay();
  const storeShown = useSourcesShown();
  const selectedNodeId = selection ? selection.nodeId : storeNodeId;
  const panelShown = selection ? showsSources(selection.panel) : storeShown;
  const shown = selectedNodeId === nodeId && panelShown;
  const dispatch =
    selection?.dispatch ??
    useChatSessionStore.getState().updateCurrentRightPanel;
  const selectNode =
    selection?.selectNode ??
    useChatSessionStore.getState().updateCurrentSelectedNodeForDocDisplay;
  return {
    shown,
    toggle: () => {
      // Closing keeps the answer selected, so opening it again keeps its
      // filters
      if (shown) {
        dispatch({ type: "hideSources" });
      } else {
        selectNode(nodeId);
        dispatch({ type: "showTab", tabId: RIGHT_PANEL_SOURCES_TAB });
      }
    },
  };
}

interface SourcesPanelProps {
  setPresentingDocument: (document: MinimalOnyxDocument) => void;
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
  const locale = useLocale();
  const { nodeId, tree, filters, dispatch } = useSources();
  const answer = nodeId === null ? undefined : tree?.get(nodeId);
  const packetCount = answer?.packets.length;

  const { cited, others } = useMemo(() => {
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
    };
    // Packets stream into the same array, so their count marks a change
  }, [answer?.documents, answer?.packets, packetCount]);

  const search = filters.search.trim().toLocaleLowerCase();
  const time = filters.updated;
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [timeOpen, setTimeOpen] = useState(false);
  const available = useMemo(
    () => [...new Set([...cited, ...others].flatMap(documentSources))],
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
  const details = new Map(
    [...cited, ...others].map((document) => [
      document.document_id,
      documentDetails(document, locale),
    ])
  );
  const detailsOf = (document: OnyxDocument) =>
    details.get(document.document_id) ?? "";
  const shows = (document: OnyxDocument) =>
    (sources.size === 0 ||
      documentSources(document).some((source) => sources.has(source))) &&
    (cutoff === null ||
      (document.updated_at !== null &&
        new Date(document.updated_at) >= cutoff)) &&
    (!search ||
      [documentTitle(document), detailsOf(document)].some((text) =>
        text.toLocaleLowerCase().includes(search)
      ));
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
      (!search || (file.name || file.id).toLocaleLowerCase().includes(search))
  );
  const filtering = search !== "" || sources.size > 0 || time !== null;

  const row = (document: OnyxDocument) => (
    <SourceRow
      key={document.document_id}
      document={document}
      details={detailsOf(document)}
      onPresent={setPresentingDocument}
    />
  );
  return (
    <div
      id={id}
      className={cn(
        "h-full w-full overflow-y-auto",
        // Under the panel's search bar, the filters start 4px below it
        !onClose && "px-2 pb-2",
        onClose && "bg-background-neutral-00 border-s"
      )}
    >
      <Section
        gap={1}
        alignItems="stretch"
        height="auto"
        padding={onClose ? 2 : 0}
      >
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
          // The filters' icons line up with the search icon and the rows' icons.
          <div className="ps-1">
            {/* Filters sit 4px apart */}
            <Section
              flexDirection="row"
              justifyContent="start"
              gap={1}
              height="auto"
            >
              <Dropdown open={sourcesOpen} onOpenChange={setSourcesOpen}>
                <Dropdown.Trigger asChild>
                  <SelectButton
                    variant="select-filter"
                    // tint-00 on the panel's tint-01
                    prominence="secondary"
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
                    // tint-00 on the panel's tint-01
                    prominence="secondary"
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
          </div>
        )}
        {shownCited.length > 0 && (
          <SourcesSection title={t("cited")}>
            {shownCited.map(row)}
          </SourcesSection>
        )}
        {shownOthers.length > 0 && (
          <SourcesSection
            // A panel with one group of documents needs no title
            title={
              shownCited.length > 0
                ? t("alsoFound")
                : attached.length > 0
                  ? t("found")
                  : undefined
            }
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
