import { render, screen, setupUser } from "@tests/setup/test-utils";
import { useAgentsFilters } from "@/sections/agents/AgentsFilters";
import type { MinimalAgent } from "@/lib/agents/types";

jest.mock("@/lib/tools/hooks", () => ({
  useAvailableTools: () => ({
    tools: [
      { id: 1, name: "alpha", display_name: "Alpha" },
      { id: 2, name: "beta", display_name: "Beta" },
      { id: 3, name: "gamma", display_name: "Gamma" },
    ],
  }),
}));
jest.mock("@/hooks/useUsers", () => ({
  __esModule: true,
  default: () => ({
    data: {
      accepted: [
        { id: "u1", email: "ann@example.com" },
        { id: "u2", email: "bob@example.com" },
        { id: "u3", email: "cat@example.com" },
      ],
    },
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: "u1", email: "ann@example.com" } }),
}));

Element.prototype.scrollIntoView = jest.fn();

const AGENTS: MinimalAgent[] = [];

function FilterButton() {
  return <>{useAgentsFilters(AGENTS).filterButton}</>;
}

function CreatorFilter() {
  return <>{useAgentsFilters(AGENTS).filterBar}</>;
}

const optionNames = () =>
  screen.getAllByRole("option").map((option) => option.textContent);

describe("useAgentsFilters", () => {
  it("moves picked rows up only when the list opens again", async () => {
    const user = setupUser();
    render(<FilterButton />);
    const trigger = screen.getByRole("button", { name: "Filter" });

    await user.click(trigger);
    // Both sections start folded while nothing is picked.
    await user.click(screen.getByRole("button", { name: /Created by/ }));
    await user.click(screen.getByRole("button", { name: /Actions/ }));
    const before = optionNames();
    await user.click(screen.getByRole("option", { name: /cat@example.com/ }));
    await user.click(screen.getByRole("option", { name: /Gamma/ }));
    // A pick keeps its place while the list is open.
    expect(optionNames()).toEqual(before);

    await user.keyboard("{Escape}");
    // Sections that hold a pick open on their own.
    await user.click(trigger);
    expect(optionNames()).toEqual([
      expect.stringContaining("cat@example.com"),
      expect.stringContaining("ann@example.com"),
      expect.stringContaining("bob@example.com"),
      expect.stringContaining("Gamma"),
      expect.stringContaining("Alpha"),
      expect.stringContaining("Beta"),
    ]);
  });

  it("leads a single filter's list with the rows picked before it opened", async () => {
    const user = setupUser();
    render(<CreatorFilter />);

    await user.click(screen.getByRole("button", { name: /Everyone/ }));
    await user.click(screen.getByRole("option", { name: /bob@example.com/ }));
    expect(optionNames()[0]).toContain("ann@example.com");

    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: /bob@example.com/ }));
    expect(optionNames()[0]).toContain("bob@example.com");
  });
});
