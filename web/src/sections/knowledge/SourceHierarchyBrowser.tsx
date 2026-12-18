"use client";

import type {
  DocumentPageCursor,
  DocumentSummary,
  HierarchyNodeSummary,
} from "@onyx-ai/shared/api";
import { Section } from "@opal/layouts";
import React, {
  useState,
  useMemo,
  useEffect,
  useCallback,
  useRef,
} from "react";
import { useLocale, useTranslations } from "next-intl";
import { getSourceMetadata } from "@/lib/connectors/utils";
import * as TableLayouts from "@/layouts/table-layouts";
import {
  Text,
  Button,
  InputCheckbox,
  CopyButton,
  Divider as OpalDivider,
  Dropdown,
  InputTypeIn,
  Spacer,
  type DropdownItem,
  SelectButton,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import {
  SvgFolder,
  SvgChevronRight,
  SvgFileText,
  SvgEye,
  SvgXCircle,
  SvgArrowUpDown,
  SvgFilter,
} from "@opal/icons";
import { ValidSources } from "@/lib/connectors/types/source";
import {
  HierarchyItem,
  HierarchyBreadcrumbProps,
  DocumentSortField,
  DocumentSortDirection,
  FolderPosition,
} from "@/lib/hierarchy/types";
import {
  fetchHierarchyNodes,
  fetchHierarchyNodeDocuments,
} from "@/lib/hierarchy/svc";
import { AgentAttachedDocument } from "@/lib/agents/types";
import { timeAgo } from "@opal/time";

// Compact, human-readable form of a node/document link, used as a secondary
// label so siblings that share a display name (common for orphaned nodes that
// fall back to the source root) remain distinguishable.
function formatLinkSubtitle(link: string | null): string | null {
  if (!link) return null;
  const stripped = link
    .replace(/^https?:\/\//i, "")
    .replace(/^www\./i, "")
    .replace(/\/+$/, "");
  return stripped || null;
}

function HierarchyBreadcrumb({
  source,
  path,
  onNavigateToRoot,
  onNavigateToNode,
}: HierarchyBreadcrumbProps) {
  const sourceMetadata = getSourceMetadata(source);
  const MAX_VISIBLE_SEGMENTS = 3;

  const shouldCollapse = path.length > MAX_VISIBLE_SEGMENTS;
  const visiblePath = shouldCollapse
    ? path.slice(path.length - MAX_VISIBLE_SEGMENTS + 1)
    : path;
  const collapsedCount = shouldCollapse
    ? path.length - MAX_VISIBLE_SEGMENTS + 1
    : 0;

  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      alignItems="center"
      gap={1}
      height="auto"
    >
      {path.length > 0 ? (
        <Button prominence="tertiary" onClick={onNavigateToRoot}>
          {sourceMetadata.displayName}
        </Button>
      ) : (
        <Text color="text-03">{sourceMetadata.displayName}</Text>
      )}

      {shouldCollapse && (
        <>
          <SvgChevronRight size={12} className="stroke-text-04" />
          <Text color="text-03" font="secondary-body">
            ...
          </Text>
        </>
      )}

      {visiblePath.map((node, visibleIndex) => {
        const actualIndex = shouldCollapse
          ? collapsedCount + visibleIndex
          : visibleIndex;
        const isLast = actualIndex === path.length - 1;

        return (
          <React.Fragment key={node.id}>
            <SvgChevronRight size={12} className="stroke-text-04" />
            {isLast ? (
              <Text color="text-03">{node.title}</Text>
            ) : (
              <Button
                prominence="tertiary"
                onClick={() => onNavigateToNode(node, actualIndex)}
              >
                {node.title}
              </Button>
            )}
          </React.Fragment>
        );
      })}
    </Section>
  );
}

// ============================================================================
// SOURCE HIERARCHY BROWSER - Browsable folder/document hierarchy for a source
// ============================================================================

function buildPathToNode(
  targetId: number,
  nodes: HierarchyNodeSummary[]
): HierarchyNodeSummary[] | null {
  const node = nodes.find((n) => n.id === targetId);
  if (!node) return null;
  if (node.parent_id === null) return [node];
  const parentPath = buildPathToNode(node.parent_id, nodes);
  if (!parentPath) return null;
  return [...parentPath, node];
}

const NO_NODES: HierarchyNodeSummary[] = [];

export interface SourceHierarchyBrowserProps {
  source: ValidSources;
  selectedDocumentIds: string[];
  onToggleDocument: (documentId: string, source: ValidSources) => void;
  onSetDocumentIds: (ids: string[]) => void;
  selectedFolderIds: number[];
  onToggleFolder: (folderId: number, source: ValidSources) => void;
  onSetFolderIds: (ids: number[]) => void;
  onDeselectAllDocuments: () => void;
  onDeselectAllFolders: () => void;
  initialAttachedDocuments?: AgentAttachedDocument[];
  onSelectionSourceChange?: (
    source: ValidSources,
    folderIds: number[],
    documentIds: string[]
  ) => void;
  // When set, automatically navigate to this node after hierarchy loads
  initialNodeId?: number;
}

export default function SourceHierarchyBrowser({
  source,
  selectedDocumentIds,
  onToggleDocument,
  onSetDocumentIds,
  selectedFolderIds,
  onToggleFolder,
  onSetFolderIds,
  onDeselectAllDocuments,
  onDeselectAllFolders,
  initialAttachedDocuments,
  onSelectionSourceChange,
  initialNodeId,
}: SourceHierarchyBrowserProps) {
  const t = useTranslations("knowledge");
  const locale = useLocale();

  const [loadedHierarchy, setLoadedHierarchy] = useState<{
    source: ValidSources;
    nodes: HierarchyNodeSummary[];
  } | null>(null);
  const allNodes =
    loadedHierarchy?.source === source ? loadedHierarchy.nodes : NO_NODES;
  const [isLoadingNodes, setIsLoadingNodes] = useState(false);
  const [nodesError, setNodesError] = useState<string | null>(null);

  const [path, setPath] = useState<HierarchyNodeSummary[]>([]);

  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [nextCursor, setNextCursor] = useState<DocumentPageCursor | null>(null);
  const [isLoadingDocuments, setIsLoadingDocuments] = useState(false);
  const [hasMoreDocuments, setHasMoreDocuments] = useState(true);

  const [searchValue, setSearchValue] = useState("");

  const [sortField, setSortField] = useState<DocumentSortField>("last_updated");
  const [sortDirection, setSortDirection] =
    useState<DocumentSortDirection>("desc");
  const [folderPosition, setFolderPosition] =
    useState<FolderPosition>("on_top");
  const [sortDropdownOpen, setSortDropdownOpen] = useState(false);
  const sortValues = new Set([
    `field:${sortField}`,
    `direction:${sortDirection}`,
    `folders:${folderPosition}`,
  ]);
  const applySortOption = (value: string) => {
    switch (value) {
      case "field:name":
        return setSortField("name");
      case "field:last_updated":
        return setSortField("last_updated");
      case "direction:asc":
        return setSortDirection("asc");
      case "direction:desc":
        return setSortDirection("desc");
      case "folders:on_top":
        return setFolderPosition("on_top");
      case "folders:mixed":
        return setFolderPosition("mixed");
    }
  };
  const sortItems: DropdownItem[] = [
    {
      kind: "group",
      title: t("browser.sort.sortBy.title"),
      items: [
        {
          kind: "option",
          value: "field:name",
          title: t("table.columns.name.header"),
        },
        {
          kind: "option",
          value: "field:last_updated",
          title: t("table.columns.lastUpdated.header"),
        },
      ],
    },
    {
      kind: "group",
      title: t("browser.sort.sortingOrder.title"),
      items: [
        {
          kind: "option",
          value: "direction:desc",
          title:
            sortField === "name"
              ? t("browser.sort.descending.name.label")
              : t("browser.sort.descending.lastUpdated.label"),
        },
        {
          kind: "option",
          value: "direction:asc",
          title:
            sortField === "name"
              ? t("browser.sort.ascending.name.label")
              : t("browser.sort.ascending.lastUpdated.label"),
        },
      ],
    },
    {
      kind: "group",
      title: t("browser.sort.folders.title"),
      items: [
        {
          kind: "option",
          value: "folders:on_top",
          title: t("browser.sort.foldersOnTop.label"),
        },
        {
          kind: "option",
          value: "folders:mixed",
          title: t("browser.sort.foldersMixed.label"),
        },
      ],
    },
  ];

  // View selected only filter state
  const [viewSelectedOnly, setViewSelectedOnly] = useState(false);

  // Store path before entering view selected mode so we can restore it
  const [savedPath, setSavedPath] = useState<HierarchyNodeSummary[]>([]);

  // Store selected document details (for showing all selected documents in view selected mode)
  // Note: useState (not useMemo) because this is modified independently when users select/deselect documents
  const [selectedDocumentDetails, setSelectedDocumentDetails] = useState<
    Map<string, DocumentSummary>
  >(() => new Map(initialAttachedDocuments?.map((doc) => [doc.id, doc]) ?? []));

  const scrollContainerRef = useRef<HTMLDivElement>(null);

  const lastPathNode = path[path.length - 1];
  const currentParentId = lastPathNode ? lastPathNode.id : null;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- loads the server's hierarchy when the source changes and drops late responses
  useEffect(() => {
    let active = true;
    const loadNodes = async () => {
      setIsLoadingNodes(true);
      setNodesError(null);
      setLoadedHierarchy(null);
      setPath([]);
      setDocuments([]);
      setNextCursor(null);
      setHasMoreDocuments(true);

      try {
        const response = await fetchHierarchyNodes(source);
        if (active) setLoadedHierarchy({ source, nodes: response.nodes });
      } catch (error) {
        if (!active) return;
        setNodesError(
          error instanceof Error
            ? error.message
            : t("browser.loadFoldersError.description")
        );
      } finally {
        if (active) setIsLoadingNodes(false);
      }
    };

    void loadNodes();
    return () => {
      active = false;
    };
  }, [source, t]);

  // Track the last initialNodeId we navigated to, so a new value (even to a
  // previously-visited node) re-triggers navigation instead of being skipped
  const lastNavigatedNodeIdRef = useRef<number | null>(null);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- opens the linked folder once its server hierarchy is available
  useEffect(() => {
    if (
      !initialNodeId ||
      allNodes.length === 0 ||
      lastNavigatedNodeIdRef.current === initialNodeId
    )
      return;
    const pathToNode = buildPathToNode(initialNodeId, allNodes);
    if (pathToNode) {
      setPath(pathToNode);
      lastNavigatedNodeIdRef.current = initialNodeId;
    }
  }, [initialNodeId, allNodes]);

  const documentRequestId = useRef(0);
  const requestedPage = useRef<{
    requestId: number;
    cursor: DocumentPageCursor;
  } | null>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- loads the server's first document page and invalidates requests for the previous list
  useEffect(() => {
    const requestId = ++documentRequestId.current;
    const loadDocuments = async () => {
      // The previous list's request was dropped and cannot end the load.
      if (allNodes.length === 0 && !nodesError) {
        setIsLoadingDocuments(false);
        return;
      }

      setIsLoadingDocuments(true);
      setDocuments([]);
      setNextCursor(null);
      setHasMoreDocuments(true);

      try {
        // We need a parent hierarchy node to fetch documents
        // For root level, we need to find the root node(s)
        const parentNodeId = currentParentId;
        if (parentNodeId === null) {
          const rootNodes = allNodes.filter((n) => n.parent_id === null);
          if (rootNodes.length === 0) {
            setHasMoreDocuments(false);
            return;
          }
          // For now, just don't load documents at root level
          // Documents are always children of a hierarchy node
          setHasMoreDocuments(false);
          return;
        }

        const response = await fetchHierarchyNodeDocuments({
          parent_hierarchy_node_id: parentNodeId,
          cursor: null,
          sort_field: sortField,
          sort_direction: sortDirection,
          folder_position: folderPosition,
        });

        if (requestId !== documentRequestId.current) return;
        setDocuments(response.documents);
        setNextCursor(response.next_cursor);
        setHasMoreDocuments(response.next_cursor !== null);
      } catch (error) {
        if (requestId === documentRequestId.current)
          console.error("Failed to load documents:", error);
      } finally {
        if (requestId === documentRequestId.current)
          setIsLoadingDocuments(false);
      }
    };

    void loadDocuments();
    return () => {
      documentRequestId.current++;
    };
  }, [
    currentParentId,
    allNodes,
    nodesError,
    sortField,
    sortDirection,
    folderPosition,
  ]);

  const loadMoreDocuments = useCallback(async () => {
    if (!hasMoreDocuments || isLoadingDocuments || !nextCursor) return;
    if (currentParentId === null) return;

    const requestId = documentRequestId.current;
    if (
      requestedPage.current?.requestId === requestId &&
      requestedPage.current.cursor === nextCursor
    )
      return;
    requestedPage.current = { requestId, cursor: nextCursor };
    setIsLoadingDocuments(true);

    try {
      const response = await fetchHierarchyNodeDocuments({
        parent_hierarchy_node_id: currentParentId,
        cursor: nextCursor,
        sort_field: sortField,
        sort_direction: sortDirection,
        folder_position: folderPosition,
      });

      if (requestId !== documentRequestId.current) return;
      setDocuments((prev) => [...prev, ...response.documents]);
      setNextCursor(response.next_cursor);
      setHasMoreDocuments(response.next_cursor !== null);
    } catch (error) {
      if (requestId === documentRequestId.current) {
        requestedPage.current = null;
        console.error("Failed to load more documents:", error);
      }
    } finally {
      if (requestId === documentRequestId.current) setIsLoadingDocuments(false);
    }
  }, [
    currentParentId,
    nextCursor,
    hasMoreDocuments,
    isLoadingDocuments,
    sortField,
    sortDirection,
    folderPosition,
  ]);

  const handleScroll = useCallback(() => {
    const container = scrollContainerRef.current;
    if (!container) return;

    const { scrollTop, scrollHeight, clientHeight } = container;
    const scrollThreshold = 100; // Load more when within 100px of bottom

    if (scrollHeight - scrollTop - clientHeight < scrollThreshold) {
      loadMoreDocuments();
    }
  }, [loadMoreDocuments]);

  // Populate selectedDocumentDetails for any documents that are already selected
  // but don't have their details stored (e.g., when editing an existing agent)
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- stores loaded document details for the selected items view
  useEffect(() => {
    if (documents.length === 0) return;

    const missingDetails = documents.filter(
      (doc) =>
        selectedDocumentIds.includes(doc.id) &&
        !selectedDocumentDetails.has(doc.id)
    );

    if (missingDetails.length > 0) {
      setSelectedDocumentDetails((prev) => {
        const updated = new Map(prev);
        missingDetails.forEach((doc) => updated.set(doc.id, doc));
        return updated;
      });
    }
  }, [documents, selectedDocumentIds, selectedDocumentDetails]);

  const childFolders = useMemo(() => {
    return allNodes.filter((node) => node.parent_id === currentParentId);
  }, [allNodes, currentParentId]);

  const items: HierarchyItem[] = useMemo(() => {
    const folderItems: HierarchyItem[] = childFolders.map((node) => ({
      type: "folder",
      data: node,
    }));
    const documentItems: HierarchyItem[] = documents.map((doc) => ({
      type: "document",
      data: doc,
    }));

    const sortedFolders = [...folderItems].sort((a, b) => {
      const aTitle = a.data.title.toLowerCase();
      const bTitle = b.data.title.toLowerCase();
      if (sortField === "name") {
        return sortDirection === "asc"
          ? aTitle.localeCompare(bTitle)
          : bTitle.localeCompare(aTitle);
      }
      // For last_updated, folders don't have timestamps, so sort by name
      return aTitle.localeCompare(bTitle);
    });

    if (folderPosition === "on_top") {
      return [...sortedFolders, ...documentItems];
    }

    // Mixed: interleave folders with documents based on sort order
    // Since folders don't have last_modified, we treat them as coming first in the sort
    // when sorting by last_updated, or we sort them alphabetically with docs by name
    if (sortField === "name") {
      const combined = [...sortedFolders, ...documentItems];
      return combined.sort((a, b) => {
        const aTitle = a.data.title.toLowerCase();
        const bTitle = b.data.title.toLowerCase();
        return sortDirection === "asc"
          ? aTitle.localeCompare(bTitle)
          : bTitle.localeCompare(aTitle);
      });
    }

    // For last_updated with mixed, put folders at the end since they don't have timestamps
    return [...documentItems, ...sortedFolders];
  }, [childFolders, documents, sortField, sortDirection, folderPosition]);

  const filteredItems = useMemo(() => {
    let result: HierarchyItem[];

    if (viewSelectedOnly) {
      // In view selected mode, show selected items from THIS source only
      // allNodes is already source-specific, so filtering against it gives us source-specific folders
      const selectedFolders: HierarchyItem[] = allNodes
        .filter((node) => selectedFolderIds.includes(node.id))
        .map((node) => ({ type: "folder" as const, data: node }));

      const nodeIdsInSource = new Set(allNodes.map((node) => node.id));

      // Only include documents whose parent belongs to this source
      const selectedDocs: HierarchyItem[] = selectedDocumentIds
        .map((docId) => selectedDocumentDetails.get(docId))
        .filter((doc): doc is DocumentSummary => doc !== undefined)
        .filter(
          (doc) => doc.parent_id !== null && nodeIdsInSource.has(doc.parent_id)
        )
        .map((doc) => ({ type: "document" as const, data: doc }));

      result = [...selectedFolders, ...selectedDocs];
    } else {
      result = items;
    }

    if (searchValue) {
      const lower = searchValue.toLowerCase();
      result = result.filter((item) =>
        item.data.title.toLowerCase().includes(lower)
      );
    }

    return result;
  }, [
    items,
    searchValue,
    viewSelectedOnly,
    selectedFolderIds,
    selectedDocumentIds,
    allNodes,
    selectedDocumentDetails,
  ]);

  // Count selected items for this source only
  const sourceSelection = useMemo(() => {
    const folderIds = allNodes
      .filter((node) => selectedFolderIds.includes(node.id))
      .map((node) => node.id);

    const nodeIdsInSource = new Set(allNodes.map((node) => node.id));
    const documentIds = selectedDocumentIds.filter((docId) => {
      const doc = selectedDocumentDetails.get(docId);
      return (
        doc && doc.parent_id !== null && nodeIdsInSource.has(doc.parent_id)
      );
    });

    return { folderIds, documentIds };
  }, [
    allNodes,
    selectedFolderIds,
    selectedDocumentIds,
    selectedDocumentDetails,
  ]);
  const currentSourceSelectedCount =
    sourceSelection.folderIds.length + sourceSelection.documentIds.length;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reports which selected IDs belong to the source once its server hierarchy and documents load
  useEffect(() => {
    onSelectionSourceChange?.(
      source,
      sourceSelection.folderIds,
      sourceSelection.documentIds
    );
  }, [source, sourceSelection, onSelectionSourceChange]);

  const visibleSelectedCount = useMemo(() => {
    return filteredItems.filter((item) => {
      const isFolder = item.type === "folder";
      if (isFolder) {
        return selectedFolderIds.includes(item.data.id as number);
      }
      return selectedDocumentIds.includes(item.data.id as string);
    }).length;
  }, [filteredItems, selectedFolderIds, selectedDocumentIds]);

  const allVisibleSelected =
    filteredItems.length > 0 && visibleSelectedCount === filteredItems.length;
  const someVisibleSelected =
    visibleSelectedCount > 0 && visibleSelectedCount < filteredItems.length;

  const handleHeaderCheckboxClick = () => {
    const visibleFolders = filteredItems.filter(
      (item) => item.type === "folder"
    );
    const visibleDocs = filteredItems.filter(
      (item) => item.type === "document"
    );
    const visibleFolderIds = visibleFolders.map(
      (item) => item.data.id as number
    );
    const visibleDocumentIds = visibleDocs.map(
      (item) => item.data.id as string
    );

    if (allVisibleSelected) {
      const newFolderIds = selectedFolderIds.filter(
        (id) => !visibleFolderIds.includes(id)
      );
      const newDocumentIds = selectedDocumentIds.filter(
        (id) => !visibleDocumentIds.includes(id)
      );
      onSetFolderIds(newFolderIds);
      onSetDocumentIds(newDocumentIds);

      setSelectedDocumentDetails((prev) => {
        const updated = new Map(prev);
        visibleDocumentIds.forEach((id) => updated.delete(id));
        return updated;
      });

      if (newFolderIds.length === 0 && newDocumentIds.length === 0) {
        setViewSelectedOnly(false);
      }
    } else {
      const newFolderIds = [
        ...selectedFolderIds,
        ...visibleFolderIds.filter((id) => !selectedFolderIds.includes(id)),
      ];
      const newDocumentIds = [
        ...selectedDocumentIds,
        ...visibleDocumentIds.filter((id) => !selectedDocumentIds.includes(id)),
      ];
      onSetFolderIds(newFolderIds);
      onSetDocumentIds(newDocumentIds);

      setSelectedDocumentDetails((prev) => {
        const updated = new Map(prev);
        visibleDocs.forEach((item) => {
          const docId = item.data.id as string;
          if (!prev.has(docId)) {
            updated.set(docId, item.data as DocumentSummary);
          }
        });
        return updated;
      });
    }
  };

  const handleNavigateToRoot = () => setPath([]);

  const handleNavigateToNode = (node: HierarchyNodeSummary, index: number) => {
    setPath((prev) => prev.slice(0, index + 1));
  };

  const handleClickIntoFolder = (folder: HierarchyNodeSummary) => {
    if (viewSelectedOnly) {
      // Exit view selected mode and navigate to the folder
      // We need to build the path to this folder from root
      const buildPathToFolder = (
        targetId: number
      ): HierarchyNodeSummary[] | null => {
        const node = allNodes.find((n) => n.id === targetId);
        if (!node) return null;
        if (node.parent_id === null) return [node];
        const parentPath = buildPathToFolder(node.parent_id);
        if (!parentPath) return null;
        return [...parentPath, node];
      };
      const pathToFolder = buildPathToFolder(folder.id);
      if (pathToFolder) {
        setPath(pathToFolder);
      } else {
        setPath([folder]);
      }
      setViewSelectedOnly(false);
    } else {
      setPath((prev) => [...prev, folder]);
    }
  };

  const handleDeselectAll = () => {
    onDeselectAllDocuments();
    onDeselectAllFolders();
    setSelectedDocumentDetails(new Map());
    setViewSelectedOnly(false);
  };

  const handleToggleViewSelected = () => {
    if (!viewSelectedOnly) {
      setSavedPath(path);
      setViewSelectedOnly(true);
      return;
    }

    setPath(savedPath);
    setViewSelectedOnly(false);
  };

  const handleItemClick = (item: HierarchyItem) => {
    if (item.type === "folder") {
      onToggleFolder(item.data.id, source);
      return;
    }
    const docId = item.data.id;
    const isCurrentlySelected = selectedDocumentIds.includes(docId);
    if (isCurrentlySelected) {
      setSelectedDocumentDetails((prev) => {
        const updated = new Map(prev);
        updated.delete(docId);
        return updated;
      });
    } else {
      setSelectedDocumentDetails((prev) => {
        const updated = new Map(prev);
        updated.set(docId, item.data);
        return updated;
      });
    }
    onToggleDocument(docId, source);
  };

  const getItemIcon = (item: HierarchyItem, isSelected: boolean) => {
    if (item.type === "folder") {
      return <SvgFolder size={16} />;
    }
    if (isSelected) {
      return <InputCheckbox checked={true} />;
    }
    return <SvgFileText size={16} />;
  };

  if (isLoadingNodes) {
    return (
      <Section height="auto" padding={4}>
        <Text color="text-03" font="secondary-body">
          {t("browser.loadingFolders.description")}
        </Text>
      </Section>
    );
  }

  if (nodesError) {
    return (
      <Section height="auto" padding={4}>
        <Text color="text-03" font="secondary-body">
          {nodesError}
        </Text>
      </Section>
    );
  }

  return (
    <Section gap={0} alignItems="stretch" justifyContent="start">
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        gap={2}
        height="auto"
      >
        <Section height="auto" width="fit">
          <InputTypeIn
            value={searchValue}
            onChange={(e) => setSearchValue(e.target.value)}
            placeholder={t("table.filter.placeholder")}
            variant="internal"
            rightChildren={
              <SvgFilter className="w-4 h-4 stroke-text-02 shrink-0" />
            }
          />
        </Section>
      </Section>

      {viewSelectedOnly ? (
        <>
          <Spacer rem={0.5} />
          <Button
            variant="action"
            prominence="tertiary"
            onClick={handleToggleViewSelected}
          >
            {t("browser.selectedItems.label")}
          </Button>
        </>
      ) : (
        (path.length > 0 || allNodes.length > 0) && (
          <>
            <Spacer rem={0.5} />
            <HierarchyBreadcrumb
              source={source}
              path={path}
              onNavigateToRoot={handleNavigateToRoot}
              onNavigateToNode={handleNavigateToNode}
            />
          </>
        )
      )}

      <Spacer rem={0.5} />

      <TableLayouts.TableRow>
        <TableLayouts.CheckboxCell>
          {filteredItems.length > 0 && (
            <InputCheckbox
              checked={allVisibleSelected}
              indeterminate={someVisibleSelected}
              onCheckedChange={handleHeaderCheckboxClick}
            />
          )}
        </TableLayouts.CheckboxCell>
        <TableLayouts.TableCell flex>
          <Text font="secondary-body" color="text-03">
            {t("table.columns.name.header")}
          </Text>
        </TableLayouts.TableCell>
        <TableLayouts.TableCell width={8}>
          <Dropdown
            width={80}
            align="end"
            open={sortDropdownOpen}
            onOpenChange={setSortDropdownOpen}
          >
            <Dropdown.Trigger asChild>
              <div>
                <SelectButton
                  variant="select-light"
                  rightIcon={SvgArrowUpDown}
                  interaction={sortDropdownOpen ? "hover" : "rest"}
                >
                  {sortField === "name"
                    ? t("table.columns.name.header")
                    : t("table.columns.lastUpdated.header")}
                </SelectButton>
              </div>
            </Dropdown.Trigger>
            <Dropdown.Data
              label={t("browser.sort.sortBy.title")}
              values={sortValues}
              onSelect={(option) => applySortOption(option.value)}
              items={sortItems}
            />
          </Dropdown>
        </TableLayouts.TableCell>
      </TableLayouts.TableRow>

      <OpalDivider paddingParallel={0} paddingPerpendicular={0} />

      <div
        ref={scrollContainerRef}
        onScroll={handleScroll}
        className="overflow-y-auto max-h-80"
      >
        {filteredItems.length === 0 && !isLoadingDocuments ? (
          <Section height="auto" padding={4}>
            <Text color="text-03" font="secondary-body">
              {path.length === 0
                ? t("browser.empty.root.description")
                : t("browser.empty.folder.description")}
            </Text>
          </Section>
        ) : (
          <Section gap={0} alignItems="stretch" height="auto">
            {filteredItems.map((item) => {
              const isFolder = item.type === "folder";
              const id = isFolder ? `folder-${item.data.id}` : item.data.id;
              const isSelected = isFolder
                ? selectedFolderIds.includes(item.data.id as number)
                : selectedDocumentIds.includes(item.data.id as string);
              const subtitle = formatLinkSubtitle(item.data.link);

              return (
                <TableLayouts.TableRow
                  key={id}
                  selected={isSelected}
                  onClick={() => handleItemClick(item)}
                >
                  <TableLayouts.CheckboxCell>
                    {getItemIcon(item, isSelected)}
                  </TableLayouts.CheckboxCell>
                  <TableLayouts.TableCell flex>
                    <Hoverable.Root group="hierarchy-row" width="full">
                      <Section
                        flexDirection="row"
                        justifyContent="start"
                        alignItems="center"
                        gap={1}
                        height="auto"
                      >
                        <Section
                          flexDirection="column"
                          justifyContent="start"
                          alignItems="stretch"
                          gap={0}
                          height="auto"
                          className="min-w-0 grow"
                        >
                          <Text
                            maxLines={1}
                            overflowTooltip
                            as="p"
                            textPosition="text-start"
                            font="main-ui-body"
                            color="text-05"
                          >
                            {item.data.title}
                          </Text>
                          {subtitle && (
                            <Text
                              maxLines={1}
                              overflowTooltip
                              as="p"
                              textPosition="text-start"
                              font="secondary-body"
                              color="text-03"
                            >
                              {subtitle}
                            </Text>
                          )}
                          {isFolder &&
                            (item.data as HierarchyNodeSummary)
                              .parent_hidden && (
                              <Text
                                maxLines={1}
                                overflowTooltip
                                as="p"
                                textPosition="text-start"
                                font="secondary-body"
                                color="text-03"
                              >
                                {t("browser.parentHidden.description")}
                              </Text>
                            )}
                        </Section>
                        {item.data.link && (
                          <Hoverable.Item
                            group="hierarchy-row"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <CopyButton
                              size="sm"
                              getCopyText={() => item.data.link ?? ""}
                              tooltip={t("browser.copyLink.tooltip")}
                            />
                          </Hoverable.Item>
                        )}
                        {isFolder && (
                          <Button
                            icon={SvgChevronRight}
                            prominence="tertiary"
                            size="sm"
                            onClick={(e) => {
                              e.stopPropagation();
                              handleClickIntoFolder(
                                item.data as HierarchyNodeSummary
                              );
                            }}
                          />
                        )}
                      </Section>
                    </Hoverable.Root>
                  </TableLayouts.TableCell>
                  <TableLayouts.TableCell width={8}>
                    <Text color="text-03" font="secondary-body">
                      {isFolder
                        ? "—"
                        : timeAgo(
                            (item.data as DocumentSummary).last_modified,
                            locale
                          ) || "—"}
                    </Text>
                  </TableLayouts.TableCell>
                </TableLayouts.TableRow>
              );
            })}

            {isLoadingDocuments && documents.length > 0 && (
              <Section height="auto" padding={2}>
                <Text color="text-03" font="secondary-body">
                  {t("browser.loadingMore.description")}
                </Text>
              </Section>
            )}
          </Section>
        )}
      </div>

      {/* Table footer - only show when items are selected for this source */}
      {currentSourceSelectedCount > 0 && (
        <>
          <Spacer rem={0.5} />
          <Section
            flexDirection="row"
            justifyContent="start"
            alignItems="center"
            gap={2}
            height="auto"
          >
            <Text color="text-03" font="secondary-body">
              {t("browser.selectedCount.label", {
                count: currentSourceSelectedCount,
              })}
            </Text>
            <Button
              icon={SvgEye}
              variant={viewSelectedOnly ? "action" : undefined}
              prominence="tertiary"
              size={viewSelectedOnly ? undefined : "sm"}
              onClick={handleToggleViewSelected}
            />
            <Button
              icon={SvgXCircle}
              prominence="tertiary"
              size="sm"
              onClick={handleDeselectAll}
            />
          </Section>
        </>
      )}
    </Section>
  );
}
