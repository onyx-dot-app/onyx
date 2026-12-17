import type {
  DocumentPageCursor,
  DocumentSummary,
  HierarchyNodeSummary,
} from "@onyx-ai/shared/api";
import { ValidSources } from "@/lib/connectors/types/source";

export type DocumentSortField = "name" | "last_updated";
export type DocumentSortDirection = "asc" | "desc";
export type FolderPosition = "on_top" | "mixed";

export interface HierarchyNodesRequest {
  source: ValidSources;
}

export interface HierarchyNodesResponse {
  nodes: HierarchyNodeSummary[];
}

export interface HierarchyNodeDocumentsRequest {
  parent_hierarchy_node_id: number;
  cursor?: DocumentPageCursor | null;
  sort_field?: DocumentSortField;
  sort_direction?: DocumentSortDirection;
  folder_position?: FolderPosition;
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
