import { ValidSources } from "@/lib/connectors/types/source";

export type DocumentSortField = "name" | "last_updated";
export type DocumentSortDirection = "asc" | "desc";
export type FolderPosition = "on_top" | "mixed";

export interface HierarchyNodeSummary {
  id: number;
  title: string;
  link: string | null;
  parent_id: number | null;
  // The user cannot see the node's own parent, so it is listed under the root.
  parent_hidden: boolean;
}

export interface HierarchyNodesRequest {
  source: ValidSources;
}

export interface HierarchyNodesResponse {
  nodes: HierarchyNodeSummary[];
}

export interface DocumentPageCursor {
  last_modified?: string | null;
  last_synced?: string | null;
  name?: string | null;
  // Document ID for tie-breaking (always required)
  document_id: string;
}

export interface HierarchyNodeDocumentsRequest {
  parent_hierarchy_node_id: number;
  cursor?: DocumentPageCursor | null;
  sort_field?: DocumentSortField;
  sort_direction?: DocumentSortDirection;
  folder_position?: FolderPosition;
}

export interface DocumentSummary {
  id: string;
  title: string;
  link: string | null;
  parent_id: number | null;
  last_modified: string | null;
  last_synced: string | null;
}

export interface HierarchyNodeDocumentsResponse {
  documents: DocumentSummary[];
  next_cursor: DocumentPageCursor | null;
  page_size: number;
  sort_field: DocumentSortField;
  sort_direction: DocumentSortDirection;
  folder_position: FolderPosition;
}

export interface ConnectedSource {
  source: ValidSources;
  connectorCount: number;
}

export type HierarchyItem =
  | { type: "folder"; data: HierarchyNodeSummary }
  | { type: "document"; data: DocumentSummary };

export interface HierarchyBreadcrumbProps {
  source: ValidSources;
  path: HierarchyNodeSummary[];
  onNavigateToRoot: () => void;
  onNavigateToNode: (node: HierarchyNodeSummary, index: number) => void;
}

export interface HierarchyNodeSearchSummary {
  id: number;
  title: string;
  link: string | null;
  parent_id: number | null;
  source: ValidSources;
}

export interface HierarchyNodeSearchResponse {
  nodes: HierarchyNodeSearchSummary[];
}
