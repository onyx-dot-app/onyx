import { useEffect } from "react";
import { useCreateModal } from "@opal/components";
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { FetchError } from "@/lib/fetcher";
import MoveDialog from "@/sections/library/MoveDialog";
import type {
  LibraryChild,
  LibraryChildrenQuery,
  LibraryFolderView,
  PaginatedReturnLibraryChild,
} from "@/lib/library/types";

const mockMoveItems = jest.fn();
const mockRevalidate = jest.fn();
jest.mock("@/lib/library/api", () => ({
  moveItems: (...args: unknown[]) => mockMoveItems(...args),
  revalidateLibrary: (...args: unknown[]) => mockRevalidate(...args),
}));

const mockToastSuccess = jest.fn();
const mockToastError = jest.fn();
const mockToastDismiss = jest.fn();
jest.mock("@opal/layouts", () => ({
  ...jest.requireActual<typeof import("@opal/layouts")>("@opal/layouts"),
  toast: {
    success: (...args: unknown[]) => mockToastSuccess(...args),
    error: (...args: unknown[]) => mockToastError(...args),
    dismiss: (...args: unknown[]) => mockToastDismiss(...args),
  },
}));

const mockGo = jest.fn();
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({ go: mockGo }),
}));

interface ToastAction {
  label: string;
  onClick: () => void;
}

/** The actions of the last success toast, by label. */
function lastToastActions(): Record<string, () => void> {
  const options = mockToastSuccess.mock.calls.at(-1)?.[1] as
    | { action?: ToastAction; actions?: ToastAction[] }
    | undefined;
  const all = [
    ...(options?.action ? [options.action] : []),
    ...(options?.actions ?? []),
  ];
  return Object.fromEntries(
    all.map((action) => [action.label, action.onClick])
  );
}

function folderView(
  id: string,
  name: string,
  path: { id: string; name: string }[]
): LibraryFolderView {
  return {
    id,
    name,
    is_root: path.length === 1,
    parent_id: path.length > 1 ? (path[path.length - 2]?.id ?? null) : null,
    searchable: true,
    breadcrumb: path,
  };
}

function child(
  kind: LibraryChild["kind"],
  id: string,
  name: string
): LibraryChild {
  return {
    kind,
    id,
    name,
    updated_at: "2026-11-01T12:00:00Z",
    size: kind === "file" ? 10 : null,
    mime_type: kind === "file" ? "text/plain" : null,
    file_id: kind === "file" ? `stored-${id}` : null,
    searchable: true,
    location: [],
    thumbnail_file_id: null,
    newest_version: null,
    newest_made_by_onyx: false,
    newest_author: null,
  };
}

const ROOT_PATH = [{ id: "root", name: "My files" }];
const FOLDERS: Record<string, LibraryFolderView> = {
  root: folderView("root", "My files", ROOT_PATH),
  plans: folderView("plans", "Plans", [
    ...ROOT_PATH,
    { id: "plans", name: "Plans" },
  ]),
  pending: folderView("pending", "Pending", [
    ...ROOT_PATH,
    { id: "pending", name: "Pending" },
  ]),
};
// The dialog asks for folders only, so the server returns no files.
const CHILDREN: Record<string, PaginatedReturnLibraryChild> = {
  root: {
    items: [
      child("folder", "moving", "Drafts"),
      child("folder", "plans", "Plans"),
      child("folder", "pending", "Pending"),
    ],
    total_items: 3,
  },
  plans: { items: [child("folder", "q1", "Q1")], total_items: 1 },
};

const mockChildrenQuery = jest.fn();
jest.mock("@/lib/library/hooks", () => {
  const actual = jest.requireActual<typeof import("@/lib/library/hooks")>(
    "@/lib/library/hooks"
  );
  return {
    useLibraryFolder: (id: string | null) => ({
      data: id ? FOLDERS[id] : undefined,
      isLoading: false,
      error: undefined,
    }),
    useLibraryChildren: (id: string | null, query: LibraryChildrenQuery) => {
      mockChildrenQuery(query);
      // "pending" never loads; another folder's rows do not stay.
      if (id === "pending") {
        return { data: undefined, isLoading: true, error: undefined };
      }
      return {
        data: id ? (CHILDREN[id] ?? { items: [], total_items: 0 }) : undefined,
        isLoading: false,
        error: undefined,
      };
    },
  };
});

const MOVING = child("folder", "moving", "Drafts");

function OpenMoveDialog({
  sourceFolderId = "root",
  item = MOVING,
}: {
  sourceFolderId?: string;
  item?: LibraryChild;
}) {
  const modal = useCreateModal();
  const { toggle } = modal;
  useEffect(() => toggle(true), [toggle]);
  return (
    <>
      <button type="button" onClick={() => toggle(true)}>
        open again
      </button>
      <modal.Provider>
        <MoveDialog
          item={item}
          sourceFolderId={sourceFolderId}
          myRootId="root"
        />
      </modal.Provider>
    </>
  );
}

beforeEach(() => {
  mockMoveItems.mockReset().mockResolvedValue([]);
  mockRevalidate.mockReset().mockResolvedValue([]);
  mockChildrenQuery.mockReset();
  mockToastSuccess.mockReset();
  mockToastError.mockReset();
  mockGo.mockReset();
});

describe("MoveDialog", () => {
  it("disables the moved folder and the source folder", async () => {
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");

    expect(within(dialog).getByText("Move Drafts")).toBeInTheDocument();
    expect(within(dialog).getByText("Drafts")).toBeInTheDocument();
    expect(mockChildrenQuery).toHaveBeenCalledWith(
      expect.objectContaining({ kind: "folder" })
    );
    expect(
      within(dialog).getByRole("table", { name: "Folders" })
    ).toBeInTheDocument();
    // The list has one order, so no column offers a sort.
    expect(
      within(dialog).queryByRole("button", { name: /sort/i })
    ).not.toBeInTheDocument();
    // The moved folder cannot be opened, so its subtree is out of reach.
    expect(
      within(dialog).queryByRole("button", { name: "Open Drafts" })
    ).not.toBeInTheDocument();
    expect(
      within(dialog).getByRole("button", { name: "Open Plans" })
    ).toBeInTheDocument();
    // The items are already in the open folder. Nothing is wrong yet, so
    // the hint says what to do.
    expect(
      within(dialog).getByRole("button", { name: "Move here" })
    ).toBeDisabled();
    expect(
      within(dialog).queryByText("The items are already in this folder.")
    ).not.toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "Pick a folder, or open one and select Move here."
      )
    ).toBeVisible();
  });

  it("leaves a dialog that opened after a slow move open", async () => {
    let finish: () => void = () => {};
    mockMoveItems.mockReturnValue(
      new Promise<void>((resolve) => {
        finish = resolve;
      })
    );
    const user = setupUser();
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByText("Plans"));
    await user.click(
      within(dialog).getByRole("button", { name: "Move into Plans" })
    );
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await user.click(screen.getByRole("button", { name: "open again" }));
    expect(await screen.findByRole("dialog")).toBeVisible();

    await act(async () => finish());
    expect(mockToastSuccess).toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeVisible();
  });

  it("picks a folder with a radio, one at a time", async () => {
    const user = setupUser();
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");

    expect(within(dialog).queryByRole("checkbox")).not.toBeInTheDocument();
    const moving = within(dialog).getByRole("radio", { name: "Pick Drafts" });
    expect(moving).toHaveAttribute("aria-disabled", "true");
    expect(moving).toHaveAccessibleDescription("You are moving this folder.");

    await user.click(within(dialog).getByText("Plans"));
    expect(
      within(dialog).getByRole("radio", { name: "Pick Plans" })
    ).toBeChecked();
    await user.click(within(dialog).getByText("Pending"));
    expect(
      within(dialog).getByRole("radio", { name: "Pick Pending" })
    ).toBeChecked();
    expect(
      within(dialog).getByRole("radio", { name: "Pick Plans" })
    ).not.toBeChecked();
    expect(
      within(dialog).getByRole("button", { name: "Move into Pending" })
    ).toBeEnabled();
  });

  it("marks the folder that holds the items as the current folder", async () => {
    const user = setupUser();
    render(<OpenMoveDialog sourceFolderId="plans" />);
    const dialog = await screen.findByRole("dialog");

    await user.click(within(dialog).getByRole("button", { name: "My files" }));
    const current = await within(dialog).findByRole("radio", {
      name: "Pick Plans",
    });
    expect(current).toHaveAttribute("aria-disabled", "true");
    expect(current).toHaveAccessibleDescription(
      "The items are already in this folder."
    );
    expect(within(dialog).getByText("Current folder")).toBeVisible();
    expect(
      within(dialog).queryByText(
        "Pick a folder, or open one and select Move here."
      )
    ).not.toBeInTheDocument();
  });

  it("hides the last folder's rows while a folder loads", async () => {
    const user = setupUser();
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");

    await user.click(
      within(dialog).getByRole("button", { name: "Open Pending" })
    );
    await waitFor(() =>
      expect(within(dialog).queryByText("Plans")).not.toBeInTheDocument()
    );
  });

  it("opens a folder and moves the items into it", async () => {
    const user = setupUser();
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");

    await user.click(
      within(dialog).getByRole("button", { name: "Open Plans" })
    );
    expect(await within(dialog).findByText("Q1")).toBeInTheDocument();
    expect(
      within(dialog).getByTestId("library-move-breadcrumb")
    ).toHaveTextContent("Plans");
    expect(
      within(dialog).queryByText("The items are already in this folder.")
    ).not.toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "Move here" }));
    await waitFor(() =>
      expect(mockMoveItems).toHaveBeenCalledWith(
        [{ kind: "folder", id: "moving" }],
        "plans"
      )
    );
    // A folder moved, so every cached file reads its new location.
    expect(mockRevalidate).toHaveBeenCalledWith([], { allFiles: true });
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
    );
  });

  it("offers Open folder and Undo on the moved toast", async () => {
    const user = setupUser();
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");

    await user.click(within(dialog).getByText("Plans"));
    await user.click(
      within(dialog).getByRole("button", { name: "Move into Plans" })
    );
    await waitFor(() => expect(mockToastSuccess).toHaveBeenCalled());
    const actions = lastToastActions();

    actions["Open folder"]?.();
    expect(mockGo).toHaveBeenCalledWith("/app/library/folders/plans");

    mockMoveItems.mockClear();
    actions["Undo"]?.();
    await waitFor(() =>
      expect(mockMoveItems).toHaveBeenCalledWith(
        [{ kind: "folder", id: "moving" }],
        "root"
      )
    );
    await waitFor(() =>
      expect(mockToastSuccess).toHaveBeenLastCalledWith("Moved 1 item back")
    );
  });

  it("says so when Undo cannot move the items back", async () => {
    const user = setupUser();
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");

    await user.click(within(dialog).getByText("Plans"));
    await user.click(
      within(dialog).getByRole("button", { name: "Move into Plans" })
    );
    await waitFor(() => expect(mockToastSuccess).toHaveBeenCalled());
    mockMoveItems.mockRejectedValue(new Error("offline"));
    lastToastActions()["Undo"]?.();
    await waitFor(() =>
      expect(mockToastError).toHaveBeenCalledWith(
        "The items could not be moved back."
      )
    );
  });

  it("rereads only the moved file for a file", async () => {
    const user = setupUser();
    render(<OpenMoveDialog item={child("file", "f1", "a.txt")} />);
    const dialog = await screen.findByRole("dialog");

    await user.click(within(dialog).getByText("Plans"));
    await user.click(
      within(dialog).getByRole("button", { name: "Move into Plans" })
    );
    await waitFor(() =>
      expect(mockRevalidate).toHaveBeenCalledWith(["f1"], { allFiles: false })
    );
  });

  it("moves into a picked row", async () => {
    const user = setupUser();
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");

    await user.click(within(dialog).getByText("Plans"));
    await user.click(
      within(dialog).getByRole("button", { name: "Move into Plans" })
    );
    await waitFor(() =>
      expect(mockMoveItems).toHaveBeenCalledWith(expect.any(Array), "plans")
    );
  });

  it("does not pick the moved folder", async () => {
    const user = setupUser();
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");

    await user.click(within(dialog).getByText("Drafts"));
    expect(
      within(dialog).getByRole("button", { name: "Move here" })
    ).toBeDisabled();
  });

  it("shows the server reason when the move fails", async () => {
    mockMoveItems.mockRejectedValue(
      new FetchError("Name taken", 409, { detail: "Plans has a.txt" })
    );
    const user = setupUser();
    render(<OpenMoveDialog />);
    const dialog = await screen.findByRole("dialog");

    await user.click(within(dialog).getByText("Plans"));
    await user.click(
      within(dialog).getByRole("button", { name: "Move into Plans" })
    );
    expect(await within(dialog).findByText("Plans has a.txt")).toBeVisible();
  });
});
