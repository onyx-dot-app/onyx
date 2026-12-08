"use client";

import React, { useCallback, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import * as TableLayouts from "@/layouts/table-layouts";
import useCCPairs from "@/hooks/useCCPairs";
import { fetchHierarchyNodeSearch } from "@/lib/hierarchy/svc";
import type {
  AgentAttachedDocument,
  AgentHierarchyNode,
} from "@/lib/agents/types";
import type {
  ConnectedSource,
  HierarchyNodeSearchSummary,
} from "@/lib/hierarchy/types";
import type { ProjectFile } from "@/lib/projects/types";
import type { DocumentSetSummary } from "@/lib/types";
import type { ValidSources } from "@/lib/connectors/types/source";
import { searchDocuments } from "@/ee/lib/search/svc";
import { Disabled } from "@opal/core";
import { Card, InputSwitch } from "@opal/components";
import { Content, InputHorizontal, Section } from "@opal/layouts";

import { KnowledgeAddView } from "@/sections/knowledge/agent-knowledge/KnowledgeAddView";
import { KnowledgeMainContent } from "@/sections/knowledge/agent-knowledge/KnowledgeMainContent";
import {
  KnowledgeSearchBar,
  KnowledgeSearchResultsPanel,
  KnowledgeSearchSidebar,
} from "@/sections/knowledge/agent-knowledge/KnowledgeSearch";
import { KnowledgeTwoColumnView } from "@/sections/knowledge/agent-knowledge/KnowledgeTwoColumnView";
import type {
  KnowledgeNavState,
  KnowledgeSearchResults,
  KnowledgeView,
} from "@/sections/knowledge/agent-knowledge/types";

interface ItemSources {
  folders: Map<number, ValidSources>;
  documents: Map<string, ValidSources>;
}

/** Records `source` for the ids that have none yet. */
function withSource<Id>(
  known: Map<Id, ValidSources>,
  ids: Id[],
  source: ValidSources
): Map<Id, ValidSources> {
  const unknown = ids.filter((id) => !known.has(id));
  if (unknown.length === 0) return known;
  const next = new Map(known);
  unknown.forEach((id) => next.set(id, source));
  return next;
}

interface AgentKnowledgePaneProps {
  enableKnowledge: boolean;
  onEnableKnowledgeChange: (enabled: boolean) => void;
  selectedSources: ValidSources[];
  onSourcesChange: (sources: ValidSources[]) => void;
  documentSets: DocumentSetSummary[];
  selectedDocumentSetIds: number[];
  onDocumentSetIdsChange: (ids: number[]) => void;
  selectedDocumentIds: string[];
  onDocumentIdsChange: (ids: string[]) => void;
  selectedFolderIds: number[];
  onFolderIdsChange: (ids: number[]) => void;
  selectedFileIds: string[];
  onFileIdsChange: (ids: string[]) => void;
  allRecentFiles: ProjectFile[];
  onFileClick?: (file: ProjectFile) => void;
  onUploadChange: (e: React.ChangeEvent<HTMLInputElement>) => void;
  hasProcessingFiles: boolean;
  initialAttachedDocuments?: AgentAttachedDocument[];
  initialHierarchyNodes?: AgentHierarchyNode[];
  vectorDbEnabled?: boolean;
}

export default function AgentKnowledgePane({
  enableKnowledge,
  onEnableKnowledgeChange,
  selectedSources,
  documentSets,
  selectedDocumentSetIds,
  onDocumentSetIdsChange,
  selectedDocumentIds,
  onDocumentIdsChange,
  selectedFolderIds,
  onFolderIdsChange,
  selectedFileIds,
  onFileIdsChange,
  allRecentFiles,
  onUploadChange,
  hasProcessingFiles,
  initialAttachedDocuments,
  initialHierarchyNodes,
  vectorDbEnabled = true,
}: AgentKnowledgePaneProps) {
  const t = useTranslations("knowledge");
  const [view, setView] = useState<KnowledgeView>("main");
  const [activeSource, setActiveSource] = useState<ValidSources | undefined>();

  const [isSearchMode, setIsSearchMode] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [committedQuery, setCommittedQuery] = useState("");
  const [activeSourceFilter, setActiveSourceFilter] =
    useState<ValidSources | null>(null);
  const [searchResults, setSearchResults] =
    useState<KnowledgeSearchResults | null>(null);
  const [isSearching, setIsSearching] = useState(false);
  const [searchError, setSearchError] = useState(false);
  const searchRequestIdRef = useRef(0);
  const [searchNavigateNodeId, setSearchNavigateNodeId] = useState<
    number | undefined
  >();
  const navStateRef = useRef<KnowledgeNavState>({
    view: "add",
    activeSource: undefined,
  });

  // Only this switch turns knowledge off, so it also leaves the views.
  function handleEnableKnowledgeChange(enabled: boolean) {
    onEnableKnowledgeChange(enabled);
    if (enabled) return;
    setView("main");
    setIsSearchMode(false);
    setSearchQuery("");
    setCommittedQuery("");
    setSearchResults(null);
    setActiveSourceFilter(null);
  }

  const { ccPairs } = useCCPairs(vectorDbEnabled);
  const connectedSources: ConnectedSource[] = useMemo(() => {
    if (!ccPairs || ccPairs.length === 0) return [];
    const sourceSet = new Set<ValidSources>();
    ccPairs.forEach((pair) => sourceSet.add(pair.source));
    return Array.from(sourceSet).map((source) => ({
      source,
      connectorCount: ccPairs.filter((p) => p.source === source).length,
    }));
  }, [ccPairs]);

  // The source of each selected folder and document, learned at selection.
  const [itemSources, setItemSources] = useState<ItemSources>(() => ({
    folders: new Map(
      (initialHierarchyNodes ?? []).map((node) => [node.id, node.source])
    ),
    documents: new Map(
      (initialAttachedDocuments ?? []).flatMap((doc) =>
        doc.source ? [[doc.id, doc.source] as const] : []
      )
    ),
  }));
  const rememberFolderSources = useCallback(
    (ids: number[], source: ValidSources) =>
      setItemSources((prev) => {
        const folders = withSource(prev.folders, ids, source);
        return folders === prev.folders ? prev : { ...prev, folders };
      }),
    []
  );
  const rememberDocumentSources = useCallback(
    (ids: string[], source: ValidSources) =>
      setItemSources((prev) => {
        const documents = withSource(prev.documents, ids, source);
        return documents === prev.documents ? prev : { ...prev, documents };
      }),
    []
  );

  const sourceSelectionCounts = useMemo(() => {
    const counts = new Map<ValidSources, number>();
    const count = (source: ValidSources | undefined) => {
      if (source) counts.set(source, (counts.get(source) ?? 0) + 1);
    };
    selectedFolderIds.forEach((id) => count(itemSources.folders.get(id)));
    selectedDocumentIds.forEach((id) => count(itemSources.documents.get(id)));
    return counts;
  }, [itemSources, selectedFolderIds, selectedDocumentIds]);

  const resultCountBySource = useMemo(() => {
    const counts = new Map<ValidSources, number>();
    if (!searchResults) return counts;
    for (const doc of searchResults.docs) {
      counts.set(doc.source_type, (counts.get(doc.source_type) ?? 0) + 1);
    }
    for (const node of searchResults.nodes) {
      counts.set(node.source, (counts.get(node.source) ?? 0) + 1);
    }
    return counts;
  }, [searchResults]);

  const hasAnyKnowledge =
    selectedDocumentSetIds.length > 0 ||
    selectedDocumentIds.length > 0 ||
    selectedFolderIds.length > 0 ||
    selectedFileIds.length > 0 ||
    selectedSources.length > 0;

  const handleNavigateToAdd = useCallback(() => setView("add"), []);
  const handleNavigateToDocumentSets = useCallback(
    () => setView("document-sets"),
    []
  );
  const handleNavigateToRecent = useCallback(() => setView("recent"), []);
  const handleNavigateToSource = useCallback((source: ValidSources) => {
    setActiveSource(source);
    setView("sources");
  }, []);

  const handleEnterSearchMode = useCallback(() => {
    if (!vectorDbEnabled) return;
    if (!isSearchMode) {
      navStateRef.current = { view, activeSource };
      setIsSearchMode(true);
      if (view === "main" || view === "add") {
        setView("add");
      }
    }
  }, [vectorDbEnabled, isSearchMode, view, activeSource]);

  const handleExitSearchMode = useCallback(() => {
    searchRequestIdRef.current++;
    setIsSearchMode(false);
    setSearchQuery("");
    setCommittedQuery("");
    setSearchResults(null);
    setSearchError(false);
    setActiveSourceFilter(null);
    setView(navStateRef.current.view);
    setActiveSource(navStateRef.current.activeSource);
  }, []);

  const runSearch = useCallback(
    async (query: string, sourceFilter: ValidSources | null) => {
      if (!query.trim() || !vectorDbEnabled) return;
      const requestId = ++searchRequestIdRef.current;
      setIsSearching(true);
      setSearchError(false);
      try {
        const [docResponse, nodeResponse] = await Promise.all([
          searchDocuments(query, {
            filters: sourceFilter ? { source_type: [sourceFilter] } : undefined,
            numHits: 30,
          }),
          fetchHierarchyNodeSearch(query, {
            sources: sourceFilter ? [sourceFilter] : undefined,
          }),
        ]);
        if (requestId !== searchRequestIdRef.current) return;
        setSearchResults({
          docs: docResponse.search_docs,
          nodes: nodeResponse.nodes,
        });
      } catch (err) {
        if (requestId !== searchRequestIdRef.current) return;
        console.error("Knowledge search failed:", err);
        setSearchResults({ docs: [], nodes: [] });
        setSearchError(true);
      } finally {
        if (requestId === searchRequestIdRef.current) {
          setIsSearching(false);
        }
      }
    },
    [vectorDbEnabled]
  );

  const handleSearchSubmit = useCallback(() => {
    if (!searchQuery.trim()) return;
    setCommittedQuery(searchQuery);
    runSearch(searchQuery, activeSourceFilter);
  }, [searchQuery, activeSourceFilter, runSearch]);

  const handleSearchClear = useCallback(() => {
    searchRequestIdRef.current++;
    setSearchQuery("");
    setCommittedQuery("");
    setSearchResults(null);
    setSearchError(false);
    setActiveSourceFilter(null);
  }, []);

  const handleSourceFilterClick = useCallback(
    (source: ValidSources | null) => {
      setActiveSourceFilter(source);
      if (committedQuery) {
        runSearch(committedQuery, source);
      }
    },
    [committedQuery, runSearch]
  );

  const handleNavigateToSearchNode = useCallback(
    (node: HierarchyNodeSearchSummary) => {
      setIsSearchMode(false);
      setSearchQuery("");
      setCommittedQuery("");
      setSearchResults(null);
      setActiveSourceFilter(null);
      setActiveSource(node.source);
      setView("sources");
      setSearchNavigateNodeId(node.id);
    },
    []
  );

  const handleDocumentSetToggle = useCallback(
    (documentSetId: number) => {
      const newIds = selectedDocumentSetIds.includes(documentSetId)
        ? selectedDocumentSetIds.filter((id) => id !== documentSetId)
        : [...selectedDocumentSetIds, documentSetId];
      onDocumentSetIdsChange(newIds);
    },
    [selectedDocumentSetIds, onDocumentSetIdsChange]
  );

  const handleFileToggle = useCallback(
    (fileId: string) => {
      const newIds = selectedFileIds.includes(fileId)
        ? selectedFileIds.filter((id) => id !== fileId)
        : [...selectedFileIds, fileId];
      onFileIdsChange(newIds);
    },
    [selectedFileIds, onFileIdsChange]
  );

  const handleDocumentToggle = useCallback(
    (documentId: string, source: ValidSources) => {
      rememberDocumentSources([documentId], source);
      const newIds = selectedDocumentIds.includes(documentId)
        ? selectedDocumentIds.filter((id) => id !== documentId)
        : [...selectedDocumentIds, documentId];
      onDocumentIdsChange(newIds);
    },
    [selectedDocumentIds, onDocumentIdsChange, rememberDocumentSources]
  );

  const handleFolderToggle = useCallback(
    (folderId: number, source: ValidSources) => {
      rememberFolderSources([folderId], source);
      const newIds = selectedFolderIds.includes(folderId)
        ? selectedFolderIds.filter((id) => id !== folderId)
        : [...selectedFolderIds, folderId];
      onFolderIdsChange(newIds);
    },
    [selectedFolderIds, onFolderIdsChange, rememberFolderSources]
  );

  const handleSelectionSourceChange = useCallback(
    (source: ValidSources, folderIds: number[], documentIds: string[]) =>
      setItemSources((prev) => {
        const folders = withSource(prev.folders, folderIds, source);
        const documents = withSource(prev.documents, documentIds, source);
        return folders === prev.folders && documents === prev.documents
          ? prev
          : { folders, documents };
      }),
    []
  );

  const handleDeselectAllDocuments = useCallback(() => {
    onDocumentIdsChange([]);
  }, [onDocumentIdsChange]);

  const handleDeselectAllFolders = useCallback(() => {
    onFolderIdsChange([]);
  }, [onFolderIdsChange]);

  const renderedContent = useMemo(() => {
    switch (view) {
      case "main":
        return (
          <KnowledgeMainContent
            hasAnyKnowledge={hasAnyKnowledge}
            selectedDocumentSetIds={selectedDocumentSetIds}
            selectedDocumentIds={selectedDocumentIds}
            selectedFolderIds={selectedFolderIds}
            selectedFileIds={selectedFileIds}
            selectedSources={selectedSources}
            onAddKnowledge={handleNavigateToAdd}
            onViewEdit={handleNavigateToAdd}
          />
        );

      case "add":
        return (
          <Section gap={2} alignItems="stretch" height="auto">
            {vectorDbEnabled && (
              <KnowledgeSearchBar
                query={searchQuery}
                onQueryChange={setSearchQuery}
                onSubmit={handleSearchSubmit}
                onClear={handleSearchClear}
                onBack={handleExitSearchMode}
                onFocus={handleEnterSearchMode}
                isSearchMode={isSearchMode}
              />
            )}
            {isSearchMode ? (
              <TableLayouts.TwoColumnLayout minHeight={18.75}>
                <KnowledgeSearchSidebar
                  connectedSources={connectedSources}
                  activeSourceFilter={activeSourceFilter}
                  onSourceFilterClick={handleSourceFilterClick}
                  resultCountBySource={resultCountBySource}
                  vectorDbEnabled={vectorDbEnabled}
                />
                <TableLayouts.ContentColumn>
                  <KnowledgeSearchResultsPanel
                    committedQuery={committedQuery}
                    searchQuery={searchQuery}
                    isSearching={isSearching}
                    searchError={searchError}
                    results={searchResults}
                    activeSourceFilter={activeSourceFilter}
                    selectedDocumentIds={selectedDocumentIds}
                    selectedFolderIds={selectedFolderIds}
                    onToggleDocument={handleDocumentToggle}
                    onToggleFolder={handleFolderToggle}
                    onNavigateToNode={handleNavigateToSearchNode}
                  />
                </TableLayouts.ContentColumn>
              </TableLayouts.TwoColumnLayout>
            ) : (
              <KnowledgeAddView
                connectedSources={connectedSources}
                onNavigateToDocumentSets={handleNavigateToDocumentSets}
                onNavigateToRecent={handleNavigateToRecent}
                onNavigateToSource={handleNavigateToSource}
                selectedDocumentSetIds={selectedDocumentSetIds}
                selectedFileIds={selectedFileIds}
                selectedSources={selectedSources}
                sourceSelectionCounts={sourceSelectionCounts}
                vectorDbEnabled={vectorDbEnabled}
              />
            )}
          </Section>
        );

      case "document-sets":
      case "sources":
      case "recent":
        return (
          <KnowledgeTwoColumnView
            activeView={view}
            activeSource={activeSource}
            connectedSources={connectedSources}
            selectedSources={selectedSources}
            selectedDocumentSetIds={selectedDocumentSetIds}
            selectedFileIds={selectedFileIds}
            selectedDocumentIds={selectedDocumentIds}
            selectedFolderIds={selectedFolderIds}
            sourceSelectionCounts={sourceSelectionCounts}
            documentSets={documentSets}
            allRecentFiles={allRecentFiles}
            onNavigateToRecent={handleNavigateToRecent}
            onNavigateToDocumentSets={handleNavigateToDocumentSets}
            onNavigateToSource={handleNavigateToSource}
            onDocumentSetToggle={handleDocumentSetToggle}
            onFileToggle={handleFileToggle}
            onToggleDocument={handleDocumentToggle}
            onToggleFolder={handleFolderToggle}
            onSetDocumentIds={onDocumentIdsChange}
            onSetFolderIds={onFolderIdsChange}
            onDeselectAllDocuments={handleDeselectAllDocuments}
            onDeselectAllFolders={handleDeselectAllFolders}
            onUploadChange={onUploadChange}
            hasProcessingFiles={hasProcessingFiles}
            initialAttachedDocuments={initialAttachedDocuments}
            onSelectionSourceChange={handleSelectionSourceChange}
            vectorDbEnabled={vectorDbEnabled}
            isSearchMode={isSearchMode}
            searchQuery={searchQuery}
            committedQuery={committedQuery}
            activeSourceFilter={activeSourceFilter}
            searchResults={searchResults}
            isSearching={isSearching}
            searchError={searchError}
            resultCountBySource={resultCountBySource}
            onSearchQueryChange={setSearchQuery}
            onSearchSubmit={handleSearchSubmit}
            onSearchClear={handleSearchClear}
            onEnterSearchMode={handleEnterSearchMode}
            onExitSearchMode={handleExitSearchMode}
            onSourceFilterClick={handleSourceFilterClick}
            onNavigateToSearchNode={handleNavigateToSearchNode}
            searchNavigateNodeId={searchNavigateNodeId}
          />
        );

      default:
        return null;
    }
  }, [
    view,
    activeSource,
    hasAnyKnowledge,
    selectedDocumentSetIds,
    selectedDocumentIds,
    selectedFolderIds,
    selectedFileIds,
    selectedSources,
    sourceSelectionCounts,
    documentSets,
    allRecentFiles,
    connectedSources,
    hasProcessingFiles,
    initialAttachedDocuments,
    vectorDbEnabled,
    onUploadChange,
    isSearchMode,
    searchQuery,
    committedQuery,
    activeSourceFilter,
    searchResults,
    isSearching,
    searchError,
    resultCountBySource,
    searchNavigateNodeId,
    handleNavigateToAdd,
    handleNavigateToDocumentSets,
    handleNavigateToRecent,
    handleNavigateToSource,
    handleDocumentSetToggle,
    handleFileToggle,
    handleDocumentToggle,
    handleFolderToggle,
    handleDeselectAllDocuments,
    handleDeselectAllFolders,
    onDocumentIdsChange,
    onFolderIdsChange,
    handleSelectionSourceChange,
    handleEnterSearchMode,
    handleExitSearchMode,
    handleSearchSubmit,
    handleSearchClear,
    handleSourceFilterClick,
    handleNavigateToSearchNode,
  ]);

  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Content
        font="main-content-emphasis"
        title={t("pane.header.title")}
        description={t("pane.header.description")}
      />

      <Card border="solid" rounding={4}>
        <Section alignItems="start" height="fit">
          <Section gap={2} alignItems="stretch" height="auto">
            <InputHorizontal
              title={t("pane.useKnowledge.title")}
              description={t("pane.useKnowledge.description")}
              withLabel
            >
              <InputSwitch
                name="enable_knowledge"
                checked={enableKnowledge}
                onCheckedChange={handleEnableKnowledgeChange}
              />
            </InputHorizontal>

            <Disabled disabled={!enableKnowledge}>
              <Section alignItems="stretch" height="auto">
                {renderedContent}
              </Section>
            </Disabled>
          </Section>
        </Section>
      </Card>
    </Section>
  );
}
