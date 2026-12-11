import { render, screen, setupUser } from "@tests/setup/test-utils";
import { ValidSources } from "@/lib/connectors/types/source";
import SourceTag from "./SourceTag";

const source = {
  id: "doc-1",
  title: "Rate limit headers inconsistent across endpoints",
  sourceType: ValidSources.Jira,
};

test("hovering an inline citation shows its details card", async () => {
  const user = setupUser();
  render(
    <SourceTag
      variant="inlineCitation"
      displayName="Jira"
      sources={[source]}
      showDetailsCard
    />
  );

  await user.hover(screen.getByText("Jira"));

  expect((await screen.findAllByText(source.title)).length).toBeGreaterThan(0);
});

test("a citation in a paragraph keeps its full title and terms in reading order", async () => {
  const user = setupUser();
  const onSourceClick = jest.fn();
  render(
    <p>
      Read{" "}
      <SourceTag
        variant="inlineCitation"
        displayName={source.title}
        sources={[source, { ...source, id: "doc-2" }]}
        onSourceClick={onSourceClick}
      />{" "}
      for details.
    </p>
  );

  const citation = screen.getByRole("button", {
    name: `${source.title} +1`,
  });
  expect(citation.querySelector("div")).toBeNull();
  await user.tab();
  expect(citation).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(onSourceClick).toHaveBeenCalledTimes(1);
});
