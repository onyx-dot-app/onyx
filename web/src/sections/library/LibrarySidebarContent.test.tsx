import { render, screen } from "@tests/setup/test-utils";
import LibrarySidebarContent from "@/sections/library/LibrarySidebarContent";

const TOP = "0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e";
const DEEP = "1c9f2d3e-6e5b-4d2c-8b8f-4e3e2d1c0b9f";
const FILE = "2d0a3e4f-7f6c-4e3d-9c9a-5f4f3e2d1c0a";

let mockPathname = "/app/library";
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
}));

const TRAIL = [
  { id: "root-1", name: "My files" },
  { id: TOP, name: "Projects" },
];
let mockTotalFolders = 1;
let mockListed = true;
let mockFoldersLoading = false;
// What the server answers for each path.
jest.mock("swr", () => ({
  ...jest.requireActual<typeof import("swr")>("swr"),
  __esModule: true,
  default: (key: string | null) => ({
    data:
      key && !(mockFoldersLoading && key.includes("/children"))
        ? mockCachedAnswer(key)
        : undefined,
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  }),
}));
// One object per key, as SWR gives: a new one each render would loop.
const mockCache = new Map<string, unknown>();
function mockCachedAnswer(key: string): unknown {
  if (!mockCache.has(key)) mockCache.set(key, mockAnswer(key));
  return mockCache.get(key);
}
function mockAnswer(key: string): unknown {
  if (key.endsWith("/drives")) return [{ id: "root-1", name: "My files" }];
  if (key.includes("/children"))
    return {
      items: mockListed ? [{ kind: "folder", id: TOP, name: "Projects" }] : [],
      total_items: mockTotalFolders,
    };
  if (key.includes(DEEP))
    return { id: DEEP, name: "Aurora", parent_id: TOP, breadcrumb: TRAIL };
  if (key.includes(FILE)) return { id: FILE, breadcrumb: TRAIL };
  return undefined;
}

function selectedLinks(): (string | null)[] {
  return screen
    .getAllByRole("link")
    .filter((link) => link.getAttribute("aria-current") === "true")
    .map((link) => link.getAttribute("aria-label") ?? link.textContent);
}

beforeEach(() => {
  mockCache.clear();
  mockPathname = "/app/library";
  mockTotalFolders = 1;
  mockListed = true;
  mockFoldersLoading = false;
});

describe("LibrarySidebarContent", () => {
  it("leads to Home, My files and the folders at its top", () => {
    render(<LibrarySidebarContent />);
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute(
      "href",
      "/app/library"
    );
    expect(screen.getByRole("link", { name: "My files" })).toHaveAttribute(
      "href",
      "/app/library/my-files"
    );
    expect(screen.getByRole("link", { name: "Projects" })).toHaveAttribute(
      "href",
      `/app/library/folders/${TOP}`
    );
    expect(screen.queryByRole("link", { name: "All folders" })).toBeNull();
  });

  it("leads to My files for the folders that are not listed", () => {
    mockTotalFolders = 300;
    render(<LibrarySidebarContent />);
    expect(screen.getByRole("link", { name: "All folders" })).toHaveAttribute(
      "href",
      "/app/library/my-files"
    );
  });

  it.each([
    ["Home", "/app/library", "Home"],
    ["My files", "/app/library/my-files", "My files"],
    ["a top folder", `/app/library/folders/${TOP}`, "Projects"],
    ["a folder in it", `/app/library/folders/${DEEP}`, "Projects"],
    ["a file in it", `/app/library/files/${FILE}`, "Projects"],
  ])("selects one place for %s", (_page, path, selected) => {
    mockPathname = path;
    render(<LibrarySidebarContent />);
    expect(selectedLinks()).toEqual([selected]);
  });

  it("selects nothing in a folder until the top folders load", () => {
    mockPathname = `/app/library/folders/${DEEP}`;
    mockFoldersLoading = true;
    render(<LibrarySidebarContent />);
    expect(selectedLinks()).toEqual([]);
  });

  it("selects My files at once on its page", () => {
    mockPathname = "/app/library/my-files";
    mockFoldersLoading = true;
    render(<LibrarySidebarContent />);
    expect(selectedLinks()).toEqual(["My files"]);
  });

  it("selects My files when the page's folder is not listed", () => {
    mockPathname = `/app/library/folders/${DEEP}`;
    mockListed = false;
    render(<LibrarySidebarContent />);
    expect(selectedLinks()).toEqual(["My files"]);
  });
});
