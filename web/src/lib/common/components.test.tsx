import { render, screen } from "@tests/setup/test-utils";
import { SearchableListBody } from "@/lib/common/components";

describe("SearchableListBody quiet", () => {
  it("shows one muted line and no illustration for an empty list", () => {
    const { container } = render(
      <SearchableListBody
        query=""
        hasMatches={false}
        item="models"
        emptyDescription="Add a model by name below."
        fillPage={false}
        quiet
      >
        <div />
      </SearchableListBody>
    );

    expect(screen.getByText("Add a model by name below.")).toBeInTheDocument();
    expect(screen.queryByText("No models")).not.toBeInTheDocument();
    expect(container.querySelector("svg")).toBeNull();
  });

  it("shows the no-results line for a search that matches nothing", () => {
    const { container } = render(
      <SearchableListBody
        query="zzz"
        hasMatches={false}
        item="models"
        emptyDescription="unused"
        fillPage={false}
        quiet
      >
        <div />
      </SearchableListBody>
    );

    expect(
      screen.getByText("No results matching that search term were found.")
    ).toBeInTheDocument();
    expect(screen.queryByText("No models found")).not.toBeInTheDocument();
    expect(container.querySelector("svg")).toBeNull();
  });
});
