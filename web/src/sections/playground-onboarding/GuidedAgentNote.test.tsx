/**
 * @jest-environment jsdom
 */
import { render, screen } from "@tests/setup/test-utils";
import type { GuidedAgentEditing } from "@/lib/playground-onboarding/hooks";
import GuidedAgentNote from "@/sections/playground-onboarding/GuidedAgentNote";

function guided(backFromDocumentSet: boolean): GuidedAgentEditing {
  return {
    template: {
      id: "hrHelper",
      name: "HR helper",
      description: "",
      instructions: "",
      starter_messages: [],
      icon_name: "BooksLine",
    },
    useCase: "hr",
    backFromDocumentSet,
  };
}

describe("guided agent note", () => {
  test("tells the creator what is left to do", () => {
    render(<GuidedAgentNote guided={guided(false)} />);

    expect(screen.getByText("We filled in HR helper for you")).toBeVisible();
    expect(
      screen.getByText(/use \+ to add your handbook, so HR helper answers/)
    ).toBeVisible();
  });

  test("says the edits are kept after making a document set", () => {
    render(<GuidedAgentNote guided={guided(true)} />);

    expect(screen.getByText(/^Your edits are kept\./)).toBeVisible();
  });
});
