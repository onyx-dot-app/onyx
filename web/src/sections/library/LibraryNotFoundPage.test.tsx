import { render, screen } from "@tests/setup/test-utils";
import LibraryNotFoundPage from "@/sections/library/LibraryNotFoundPage";

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({
    go: jest.fn(),
    linkTo: (href: string) => ({ href, onClick: jest.fn() }),
  }),
}));

describe("LibraryNotFoundPage", () => {
  it("says the Library page does not exist and leads to My files", () => {
    render(<LibraryNotFoundPage />);
    expect(
      screen.getByText("This Library page does not exist")
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open My files" })).toHaveAttribute(
      "href",
      "/app/library/my-files"
    );
  });
});
