import {
  fireEvent,
  render,
  screen,
  setupUser,
  within,
} from "@tests/setup/test-utils";
import LibraryTable from "@/sections/library/LibraryTable";
import type { LibraryChild, LibrarySortState } from "@/lib/library/types";

let mockIsMobile = false;
jest.mock("@/hooks/useScreenSize", () => ({
  __esModule: true,
  default: () => ({ isMobile: mockIsMobile }),
}));

afterEach(() => {
  mockIsMobile = false;
});

function child(kind: LibraryChild["kind"], index: number): LibraryChild {
  return {
    kind,
    id: `${kind}-${index}`,
    name: kind === "folder" ? `Folder ${index}` : `File ${index}.txt`,
    updated_at: "2026-11-01T12:00:00Z",
    size: kind === "folder" ? null : 1024 * index,
    mime_type: kind === "folder" ? null : "text/plain",
    file_id: kind === "folder" ? null : `stored-${index}`,
    searchable: true,
    location: [],
    thumbnail_file_id: null,
    newest_version: null,
    newest_made_by_onyx: false,
    newest_author: null,
  };
}

// A server page: folders first, then files.
const PAGE: LibraryChild[] = [
  ...Array.from({ length: 10 }, (_, i) => child("folder", i + 1)),
  ...Array.from({ length: 50 }, (_, i) => child("file", i + 1)),
];

function renderTable(props: Partial<Parameters<typeof LibraryTable>[0]> = {}) {
  const onPageChange = jest.fn<void, [number]>();
  const onSortChange = jest.fn<void, [LibrarySortState]>();
  const onOpen = jest.fn<void, [LibraryChild]>();
  render(
    <LibraryTable
      label="My files"
      items={PAGE}
      totalItems={150}
      pageSize={60}
      onPageChange={onPageChange}
      initialSort={{ sort: "name", order: "asc" }}
      onSortChange={onSortChange}
      onOpen={onOpen}
      {...props}
    />
  );
  return { onPageChange, onSortChange, onOpen };
}

function bodyRowNames(): string[] {
  return screen
    .getAllByRole("row", { name: /^Open / })
    .map((row) => row.getAttribute("aria-label") ?? "");
}

test("renders a page of 60 rows with folders first", () => {
  renderTable();
  const names = bodyRowNames();
  expect(names).toHaveLength(60);
  expect(names.slice(0, 10)).toEqual(
    PAGE.slice(0, 10).map((row) => `Open ${row.name}`)
  );
  expect(names[10]).toBe("Open File 1.txt");
  expect(screen.getByText("Modified")).toBeVisible();
  expect(screen.getByText("Size")).toBeVisible();
});

test("a file row has an Ask Onyx button, and a folder row has none", async () => {
  const user = setupUser();
  const onAskOnyx = jest.fn();
  const { onOpen } = renderTable({
    onAskOnyx,
    rowActions: () => [
      { kind: "action", id: "rename", title: "Rename", onSelect: jest.fn() },
    ],
  });

  await user.click(
    screen.getByRole("button", { name: "Ask Onyx about File 3.txt" })
  );
  expect(onAskOnyx).toHaveBeenCalledWith(PAGE[12]);
  expect(onOpen).not.toHaveBeenCalled();
  expect(
    screen.queryByRole("button", { name: "Ask Onyx about Folder 1" })
  ).toBeNull();
});

test("sorts by size", async () => {
  const user = setupUser();
  const { onSortChange } = renderTable();
  await user.click(screen.getByRole("button", { name: "Sort by Size" }));
  expect(onSortChange).toHaveBeenLastCalledWith({
    sort: "size",
    order: expect.stringMatching(/^(asc|desc)$/),
  });
});

test("changes page through onPageChange", async () => {
  const user = setupUser();
  const { onPageChange } = renderTable();
  expect(onPageChange).toHaveBeenLastCalledWith(0);

  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(onPageChange).toHaveBeenLastCalledWith(1);
});

test("changes sort through onSortChange and resets the page", async () => {
  const user = setupUser();
  const { onPageChange, onSortChange } = renderTable();
  expect(onSortChange).toHaveBeenLastCalledWith({
    sort: "name",
    order: "asc",
  });

  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(onPageChange).toHaveBeenLastCalledWith(1);

  const updated = screen.getByRole("columnheader", { name: /Modified/ });
  await user.click(
    within(updated).getByRole("button", { name: "Sort by Modified" })
  );
  expect(onSortChange).toHaveBeenLastCalledWith({
    sort: "updated",
    order: expect.stringMatching(/^(asc|desc)$/),
  });
  expect(onPageChange).toHaveBeenLastCalledWith(0);

  const name = screen.getByRole("columnheader", { name: /Name/ });
  await user.click(within(name).getByRole("button", { name: "Sort by Name" }));
  expect(onSortChange).toHaveBeenLastCalledWith({
    sort: "name",
    order: "asc",
  });
});

test("opens a row on click and has no row checkboxes", async () => {
  const user = setupUser();
  const { onOpen } = renderTable();

  await user.click(screen.getByText("Folder 2"));
  expect(onOpen).toHaveBeenCalledWith(PAGE[1]);
  expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
});

test("the row menu runs its actions", async () => {
  const user = setupUser();
  const onRename = jest.fn();
  renderTable({
    rowActions: (row) => [
      {
        kind: "action",
        id: "rename",
        title: "Rename",
        onSelect: () => onRename(row),
      },
    ],
  });

  await user.click(screen.getByRole("button", { name: "More for File 3.txt" }));
  await user.click(screen.getByRole("menuitem", { name: "Rename" }));
  expect(onRename).toHaveBeenCalledWith(PAGE[12]);
});

test("a right-click on a row opens its menu, with focus on the menu button", async () => {
  const user = setupUser();
  const onRename = jest.fn();
  const { onOpen } = renderTable({
    rowActions: (row) => [
      {
        kind: "action",
        id: "rename",
        title: "Rename",
        onSelect: () => onRename(row),
      },
    ],
  });

  const event = fireEvent.contextMenu(screen.getByText("File 3.txt"), {
    clientX: 40,
    clientY: 60,
  });
  // A canceled event: the browser shows no menu of its own.
  expect(event).toBe(false);
  expect(
    screen.getByRole("button", { name: "More for File 3.txt" })
  ).toHaveFocus();
  await user.click(await screen.findByRole("menuitem", { name: "Rename" }));
  expect(onRename).toHaveBeenCalledWith(PAGE[12]);
  expect(onOpen).not.toHaveBeenCalled();
  expect(screen.queryByRole("menuitem")).not.toBeInTheDocument();
});

test("a row with no menu keeps the browser's menu", () => {
  renderTable({ rowActions: () => [] });
  expect(fireEvent.contextMenu(screen.getByText("File 3.txt"))).toBe(true);
  expect(screen.queryByRole("menu")).not.toBeInTheDocument();
});

test("a phone shows the date and size under the name", async () => {
  mockIsMobile = true;
  const user = setupUser();
  const { onSortChange } = renderTable();
  expect(screen.queryByText("Size")).not.toBeInTheDocument();
  expect(screen.queryByText("Modified")).not.toBeInTheDocument();
  expect(screen.getByText("Folder 1")).toBeVisible();
  expect(
    // The date label depends on today, so only the parts around it are fixed.
    screen.getByText(/^.+ · 1 kB$/)
  ).toBeVisible();

  // The header popover sorts by the hidden columns, with no "manual" entry.
  const header = screen.getAllByRole("columnheader").at(-1)!;
  await user.click(within(header).getByRole("button", { name: "Sort" }));
  expect(screen.queryByText("Manual Ordering")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Modified" }));
  expect(onSortChange).toHaveBeenLastCalledWith({
    sort: "updated",
    order: "asc",
  });
});

test("a header click cycles asc and desc, and never clears the sort", async () => {
  const user = setupUser();
  const { onSortChange } = renderTable();
  const name = screen.getByRole("columnheader", { name: /Name/ });
  const sortButton = within(name).getByRole("button", { name: "Sort by Name" });

  await user.click(sortButton);
  expect(onSortChange).toHaveBeenLastCalledWith({
    sort: "name",
    order: "desc",
  });

  await user.click(sortButton);
  expect(onSortChange).toHaveBeenLastCalledWith({ sort: "name", order: "asc" });
});

test("a smaller total moves the page back to the last page", async () => {
  const user = setupUser();
  const onPageChange = jest.fn<void, [number]>();
  const props = {
    label: "My files",
    items: PAGE,
    pageSize: 60,
    onPageChange,
    onOpen: jest.fn(),
  };
  const { rerender } = render(<LibraryTable {...props} totalItems={61} />);
  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(onPageChange).toHaveBeenLastCalledWith(1);

  // A placeholder total while loading keeps the page.
  rerender(<LibraryTable {...props} totalItems={0} isLoading />);
  expect(onPageChange).toHaveBeenLastCalledWith(1);

  rerender(<LibraryTable {...props} totalItems={60} />);
  expect(onPageChange).toHaveBeenLastCalledWith(0);
});

test("an empty list hides the footer and paging", () => {
  renderTable({
    items: [],
    totalItems: 0,
    emptyState: <p>Nothing here</p>,
  });
  expect(screen.getByText("Nothing here")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Next page" })
  ).not.toBeInTheDocument();
  expect(screen.queryByText(/of 0/)).not.toBeInTheDocument();
});

test("a list with rows keeps the paging", () => {
  renderTable();
  expect(screen.getByRole("button", { name: "Next page" })).toBeVisible();
});
