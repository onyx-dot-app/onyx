import { render, screen, setupUser } from "@tests/setup/test-utils";
import MemoryFileLines from "@/sections/settings/MemoryFileLines";

test("a line with sources opens its chats", async () => {
  const user = setupUser();
  render(
    <MemoryFileLines
      onOpenChat={jest.fn()}
      file={{
        path: "MEMORY.md",
        content: "- Keeps bees\n- Lives in Oslo",
        updated_at: "2026-12-07T10:00:00Z",
        sources: [
          {
            line: "- Keeps bees",
            chats: [{ id: "chat-1", title: "Bees" }],
            dream: false,
            added_at: "2026-12-07T10:00:00Z",
          },
        ],
      }}
    />
  );

  // Only the line with a known source has a badge.
  const badges = screen.getAllByRole("button", { name: "Sources" });
  expect(badges).toHaveLength(1);
  await user.click(badges[0]!);
  expect(await screen.findByText("Bees")).toBeInTheDocument();
  expect(screen.getByText(/Added/)).toBeInTheDocument();
});
