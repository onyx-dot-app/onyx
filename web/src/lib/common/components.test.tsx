import { render, screen } from "@tests/setup/test-utils";
import { Button } from "@opal/components";
import {
  MissingState,
  NoItems,
  NoResults,
  SearchableListBody,
} from "@/lib/common/components";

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

describe("empty states", () => {
  it("NoItems takes its own title and an action under the message", () => {
    render(
      <NoItems
        item="files"
        title="This folder is empty"
        fillPage={false}
        action={<Button>Upload</Button>}
      />
    );
    expect(screen.getByText("This folder is empty")).toBeInTheDocument();
    expect(screen.queryByText("No files")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Upload" })).toBeInTheDocument();
  });

  it("NoResults takes its own title and description", () => {
    render(
      <NoResults
        title="Nothing matches"
        description="Try other words."
        fillPage={false}
      />
    );
    expect(screen.getByText("Nothing matches")).toBeInTheDocument();
    expect(screen.getByText("Try other words.")).toBeInTheDocument();
  });

  it("MissingState links its way out", () => {
    render(
      <MissingState
        title="Not found"
        description="It is gone."
        action={{ label: "Go home", href: "/app" }}
      />
    );
    expect(screen.getByText("Not found")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go home" })).toHaveAttribute(
      "href",
      "/app"
    );
  });
});
