/**
 * @jest-environment jsdom
 */
import { Text } from "@opal/components";
import { render, screen } from "@tests/setup/test-utils";
import { KnowledgeMainContent } from "@/sections/knowledge/agent-knowledge/KnowledgeMainContent";

function renderContent(hasAnyKnowledge: boolean) {
  render(
    <KnowledgeMainContent
      hasAnyKnowledge={hasAnyKnowledge}
      selectedDocumentSetIds={hasAnyKnowledge ? [1] : []}
      selectedDocumentIds={[]}
      selectedFolderIds={[]}
      selectedFileIds={[]}
      selectedSources={[]}
      onAddKnowledge={jest.fn()}
      onViewEdit={jest.fn()}
      emptyHint={<Text>Hint</Text>}
    />
  );
}

describe("knowledge main content", () => {
  test("shows the empty hint while nothing is picked", () => {
    renderContent(false);

    expect(screen.getByText("Hint")).toBeVisible();
    expect(screen.getByLabelText("knowledge-add-button")).toBeVisible();
  });

  test("drops the empty hint once something is picked", () => {
    renderContent(true);

    expect(screen.queryByText("Hint")).not.toBeInTheDocument();
    expect(screen.getByLabelText("knowledge-view-edit")).toBeVisible();
  });
});
