import type {
  ItemKind,
  NameTakenOutcome,
  PatchItemRequest as ApiPatchItemRequest,
  LibrarySort,
  Rejected,
  Uploaded,
} from "@onyx-ai/shared/api";

export type {
  ChangeKind,
  CreateFolderRequest,
  DeletedItems,
  ItemKind,
  ItemsRequest,
  LibraryChangeStatus,
  LibraryChild,
  LibraryCrumb,
  LibraryFeedEntryView,
  LibraryFileChangeView,
  LibraryFileFeedView,
  LibraryFileView,
  LibraryFolderView,
  LibraryItemRef,
  LibraryOwner,
  LibrarySort,
  LibraryVersionView,
  MoveRequest,
  OnConflict,
  PaginatedReturnLibraryChild,
  RestoreRequest,
  SaveToLibraryRequest,
  UnitChange,
} from "@onyx-ai/shared/api";

// Moves go only through POST /library/move; the server refuses parent_id.
export type PatchItemRequest = Omit<ApiPatchItemRequest, "parent_id">;

export type SortOrder = "asc" | "desc";

/** The key of the one change that an Office format gives (`WHOLE_FILE_KEY`). */
export const WHOLE_FILE_KEY = "file";

export type UploadOutcome = Uploaded | NameTakenOutcome | Rejected;

export interface LibraryPageQuery {
  page: number;
  pageSize: number;
}

export interface LibraryChildrenQuery extends LibraryPageQuery {
  sort: LibrarySort;
  order: SortOrder;
  /** Lists only this kind; the total counts only it too. */
  kind?: ItemKind;
}

export type LibrarySortState = Pick<LibraryChildrenQuery, "sort" | "order">;
