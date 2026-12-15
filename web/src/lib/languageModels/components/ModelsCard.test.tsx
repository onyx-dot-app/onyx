import { render, screen } from "@tests/setup/test-utils";
import { ModelsCard } from "@/lib/languageModels/components";

describe("ModelsCard", () => {
  it("shows the empty line, not no-results, when an empty list keeps a search", () => {
    render(
      <ModelsCard
        title="Models"
        description="Select models."
        query="gpt"
        onQueryChange={() => {}}
        hasModels={false}
        hasMatches={false}
        emptyDescription="Fetch models or add one by name below."
      >
        <div />
      </ModelsCard>
    );

    expect(
      screen.getByText("Fetch models or add one by name below.")
    ).toBeInTheDocument();
    expect(
      screen.queryByText("No results matching that search term were found.")
    ).not.toBeInTheDocument();
  });
});
