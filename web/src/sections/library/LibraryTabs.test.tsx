import {
  act,
  render,
  screen,
  waitFor,
  setupUser,
} from "@tests/setup/test-utils";
import { DirectionProvider } from "@radix-ui/react-direction";
import LibraryTabs from "@/sections/library/LibraryTabs";
import { FetchError } from "@/lib/fetcher";
import {
  clearWindowPlaces,
  rememberWindowPlace,
} from "@/lib/sidebar/windowPlaces";
import {
  openFileTab,
  resetLibraryTabsStore,
  selectLibraryTabsUser,
  updateLibraryTabs,
} from "@/lib/library/tabs";

const A = "0b8f1c2e-5d4a-4c1b-9a7e-3f2d1c0b9a8e";
const B = "1c9f2d3e-6e5b-4d2c-8b8f-4e3e2d1c0b9f";
const NAMES: Record<string, string> = { [A]: "plan.md", [B]: "data.csv" };
// The read error of a tab whose file the viewer cannot read.
const mockErrors: Record<string, Error> = {};

let mockPathname = `/app/library/files/${A}`;
const mockGo = jest.fn();
jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({ go: mockGo }),
  usePathname: () => mockPathname,
  useSearchParams: () => new URLSearchParams(),
}));

jest.mock("@/lib/users/hooks", () => ({
  useCurrentUser: () => ({ user: { id: "user-1" } }),
}));

jest.mock("@/lib/library/hooks", () => ({
  useLibraryFile: (id: string) =>
    mockErrors[id]
      ? { data: undefined, error: mockErrors[id] }
      : { data: { name: NAMES[id] } },
}));

describe("LibraryTabs", () => {
  beforeEach(() => {
    window.localStorage.clear();
    clearWindowPlaces();
    resetLibraryTabsStore();
    mockGo.mockClear();
    mockPathname = `/app/library/files/${A}`;
    for (const id of Object.keys(mockErrors)) delete mockErrors[id];
    selectLibraryTabsUser("user-1");
    updateLibraryTabs((state) =>
      openFileTab(
        openFileTab(state, { id: A, url: `/app/library/files/${A}` }, null),
        { id: B, url: `/app/library/files/${B}` },
        A
      )
    );
  });

  it("shows the Library tab and each file, with the URL's file selected", () => {
    render(<LibraryTabs />);
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      "Library",
      "plan.md",
      "data.csv",
    ]);
    expect(tabs[1]).toHaveAttribute("aria-selected", "true");
  });

  it("points the Library tab at the Library's last list or folder page", () => {
    render(<LibraryTabs />);
    expect(screen.getByRole("tab", { name: "Library" })).toHaveAttribute(
      "href",
      "/app/library"
    );
    act(() => rememberWindowPlace("library", "/app/library/my-files"));
    expect(screen.getByRole("tab", { name: "Library" })).toHaveAttribute(
      "href",
      "/app/library/my-files"
    );
  });

  it("closes a missing file's tab, and names another failure File", async () => {
    mockErrors[A] = new FetchError("failed", 500, null);
    mockErrors[B] = new FetchError("missing", 404, null);
    render(<LibraryTabs />);
    await waitFor(() =>
      expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
        "Library",
        "File",
      ])
    );
    expect(mockGo).not.toHaveBeenCalled();
  });

  it("keeps the open tab of a missing file, named Not found", () => {
    mockErrors[A] = new FetchError("missing", 404, null);
    render(<LibraryTabs />);
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "Library",
      "Not found",
      "data.csv",
    ]);
  });

  it("closing the active tab opens its right neighbor", async () => {
    const user = setupUser();
    render(<LibraryTabs />);
    await user.click(screen.getByRole("button", { name: "Close plan.md" }));
    expect(mockGo).toHaveBeenCalledWith(`/app/library/files/${B}`);
    expect(screen.getAllByRole("tab")).toHaveLength(2);
  });

  it("closing an inactive tab does not navigate", async () => {
    const user = setupUser();
    render(<LibraryTabs />);
    await user.click(screen.getByRole("button", { name: "Close data.csv" }));
    expect(mockGo).not.toHaveBeenCalled();
  });

  it("moves focus with the arrow keys and closes with Delete", async () => {
    const user = setupUser();
    render(<LibraryTabs />);
    screen.getByRole("tab", { name: "plan.md" }).focus();
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "data.csv" })).toHaveFocus();
    await user.keyboard("{Delete}");
    expect(screen.queryByRole("tab", { name: "data.csv" })).toBeNull();
    expect(mockGo).not.toHaveBeenCalled();
  });

  it("moves focus the other way with the arrow keys in a right-to-left page", async () => {
    const user = setupUser();
    render(
      <DirectionProvider dir="rtl">
        <LibraryTabs />
      </DirectionProvider>
    );
    screen.getByRole("tab", { name: "plan.md" }).focus();
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByRole("tab", { name: "data.csv" })).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "plan.md" })).toHaveFocus();
  });
});
