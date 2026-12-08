import { render, screen, setupUser } from "@tests/setup/test-utils";
import MemoryFileLines from "@/sections/settings/MemoryFileLines";

test("a line with sources opens its chats", async () => {
  const user = setupUser();
  render(
    <MemoryFileLines
      onOpenFile={jest.fn()}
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

test("a [[link]] to another memory file opens it", async () => {
  const user = setupUser();
  const onOpenFile = jest.fn();
  render(
    <MemoryFileLines
      onOpenFile={onOpenFile}
      onOpenChat={jest.fn()}
      file={{
        path: "MEMORY.md",
        content: "- [[travel]]: trips and preferences",
        updated_at: "2026-12-07T10:00:00Z",
        sources: [],
      }}
    />
  );
  await user.click(screen.getByRole("link", { name: "travel" }));
  expect(onOpenFile).toHaveBeenCalledWith("travel.md");
});

test("a [[link]] with Claude's /memories/ path opens the stored file", async () => {
  const user = setupUser();
  const onOpenFile = jest.fn();
  render(
    <MemoryFileLines
      onOpenFile={onOpenFile}
      onOpenChat={jest.fn()}
      file={{
        path: "MEMORY.md",
        content: "- [[/memories/projects/billing.md]]: billing decisions",
        updated_at: "2026-12-07T10:00:00Z",
        sources: [],
      }}
    />
  );
  await user.click(
    screen.getByRole("link", { name: "/memories/projects/billing.md" })
  );
  expect(onOpenFile).toHaveBeenCalledWith("projects/billing.md");
});
