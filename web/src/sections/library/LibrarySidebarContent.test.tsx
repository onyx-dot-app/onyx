import { render, screen } from "@tests/setup/test-utils";
import LibrarySidebarContent from "@/sections/library/LibrarySidebarContent";

let mockPathname = "/app/library";
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => mockPathname,
}));
jest.mock("@/lib/library/hooks", () => ({
  useCurrentLibraryView: () =>
    jest
      .requireActual<typeof import("@/lib/library/paths")>(
        "@/lib/library/paths"
      )
      .libraryViewOf(mockPathname),
}));

describe("LibrarySidebarContent", () => {
  it("leads to All and My files, with no Shared with me or Trash", () => {
    mockPathname = "/app/library";
    render(<LibrarySidebarContent />);
    expect(screen.getByRole("link", { name: "My files" })).toHaveAttribute(
      "href",
      "/app/library/my-files"
    );
    expect(screen.queryByRole("link", { name: "Shared with me" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Trash" })).toBeNull();
  });
});
