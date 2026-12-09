/**
 * @jest-environment jsdom
 */
import { render, screen } from "@tests/setup/test-utils";
import GuidedKnowledgeHint from "@/sections/playground-onboarding/GuidedKnowledgeHint";

describe("guided knowledge hint", () => {
  test("makes a document set and comes back to the same template", () => {
    render(<GuidedKnowledgeHint templateId="hrHelper" />);

    const link = screen.getByRole("link", { name: "Create a Document Set" });
    const url = new URL(link.getAttribute("href") ?? "", "http://localhost");
    expect(url.pathname).toBe("/admin/documents/sets/new");
    expect(url.searchParams.get("return_to")).toBe(
      "/app/agents/create?guided=hrHelper&back=set"
    );
  });
});
