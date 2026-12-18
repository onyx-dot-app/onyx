import type { HierarchyNodeSummary } from "@onyx-ai/shared/api";
import { act, render, screen, waitFor } from "@tests/setup/test-utils";
import { ValidSources } from "@/lib/connectors/types/source";
import {
  fetchHierarchyNodeDocuments,
  fetchHierarchyNodes,
} from "@/lib/hierarchy/svc";
import type {
  HierarchyNodeDocumentsResponse,
  HierarchyNodesResponse,
} from "@/lib/hierarchy/types";
import SourceHierarchyBrowser from "./SourceHierarchyBrowser";

jest.mock("@/lib/hierarchy/svc");

const fetchNodes = jest.mocked(fetchHierarchyNodes);
const fetchDocuments = jest.mocked(fetchHierarchyNodeDocuments);
const selection = {
  selectedDocumentIds: [],
  selectedFolderIds: [],
  onToggleDocument: jest.fn(),
  onSetDocumentIds: jest.fn(),
  onToggleFolder: jest.fn(),
  onSetFolderIds: jest.fn(),
  onDeselectAllDocuments: jest.fn(),
  onDeselectAllFolders: jest.fn(),
};

function node(id: number, title: string): HierarchyNodeSummary {
  return {
    id,
    title,
    parent_id: null,
    parent_hidden: false,
    link: null,
  };
}

function documents(
  parentId: number,
  title: string
): HierarchyNodeDocumentsResponse {
  return {
    documents: [
      {
        id: String(parentId),
        title,
        parent_id: parentId,
        link: null,
        last_modified: null,
        last_synced: null,
      },
    ],
    next_cursor: null,
    page_size: 1,
    sort_field: "last_updated",
    sort_direction: "desc",
    folder_position: "on_top",
  };
}

beforeEach(() => {
  fetchNodes.mockReset();
  fetchDocuments.mockReset();
});

test("a late hierarchy response cannot replace the selected source", async () => {
  const previous = Promise.withResolvers<HierarchyNodesResponse>();
  fetchNodes
    .mockReturnValueOnce(previous.promise)
    .mockResolvedValueOnce({ nodes: [node(2, "Notion folder")] });

  const { rerender } = render(
    <SourceHierarchyBrowser {...selection} source={ValidSources.GoogleDrive} />
  );
  rerender(
    <SourceHierarchyBrowser {...selection} source={ValidSources.Notion} />
  );

  expect(await screen.findByText("Notion folder")).toBeInTheDocument();
  await act(async () => {
    previous.resolve({ nodes: [node(1, "Drive folder")] });
  });

  expect(screen.getByText("Notion folder")).toBeInTheDocument();
  expect(screen.queryByText("Drive folder")).toBeNull();
});

test("a late document page cannot replace the open folder", async () => {
  const previous = Promise.withResolvers<HierarchyNodeDocumentsResponse>();
  fetchNodes.mockResolvedValue({
    nodes: [node(1, "First folder"), node(2, "Second folder")],
  });
  fetchDocuments.mockImplementation(({ parent_hierarchy_node_id }) =>
    parent_hierarchy_node_id === 1
      ? previous.promise
      : Promise.resolve(documents(2, "Current document"))
  );

  const { rerender } = render(
    <SourceHierarchyBrowser
      {...selection}
      source={ValidSources.Notion}
      initialNodeId={1}
    />
  );
  await waitFor(() =>
    expect(fetchDocuments).toHaveBeenCalledWith(
      expect.objectContaining({ parent_hierarchy_node_id: 1 })
    )
  );
  rerender(
    <SourceHierarchyBrowser
      {...selection}
      source={ValidSources.Notion}
      initialNodeId={2}
    />
  );

  expect(await screen.findByText("Current document")).toBeInTheDocument();
  await act(async () => {
    previous.resolve(documents(1, "Previous document"));
  });

  expect(screen.getByText("Current document")).toBeInTheDocument();
  expect(screen.queryByText("Previous document")).toBeNull();
});

test("a source with no folders shows its empty state after a dropped document request", async () => {
  const pending = Promise.withResolvers<HierarchyNodeDocumentsResponse>();
  fetchNodes
    .mockResolvedValueOnce({ nodes: [node(1, "Notion folder")] })
    .mockResolvedValueOnce({ nodes: [] });
  fetchDocuments.mockReturnValue(pending.promise);

  const { rerender } = render(
    <SourceHierarchyBrowser
      {...selection}
      source={ValidSources.Notion}
      initialNodeId={1}
    />
  );
  await waitFor(() => expect(fetchDocuments).toHaveBeenCalled());
  rerender(
    <SourceHierarchyBrowser {...selection} source={ValidSources.GoogleDrive} />
  );

  expect(
    await screen.findByText("Select a folder to browse documents.")
  ).toBeInTheDocument();
});
