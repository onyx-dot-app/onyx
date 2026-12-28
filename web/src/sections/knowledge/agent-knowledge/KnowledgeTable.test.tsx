import { render, screen, setupUser } from "@tests/setup/test-utils";
import { KnowledgeTable } from "@/sections/knowledge/agent-knowledge/KnowledgeTable";

function renderTable() {
  const onToggleItem = jest.fn();
  render(
    <KnowledgeTable
      items={[{ id: "file-1", name: "notes.txt" }]}
      columns={[{ key: "name", header: "Name", render: (item) => item.name }]}
      getItemId={(item) => item.id}
      selectedIds={[]}
      onToggleItem={onToggleItem}
    />
  );
  return onToggleItem;
}

describe("KnowledgeTable", () => {
  it.each([" ", "{Enter}"])(
    "toggles a row once when its checkbox gets the key %j",
    async (key) => {
      const user = setupUser();
      const onToggleItem = renderTable();

      screen.getByRole("checkbox").focus();
      await user.keyboard(key);

      expect(onToggleItem).toHaveBeenCalledTimes(1);
    }
  );

  it.each(["checkbox", "name"])(
    "toggles a row once on a click on its %s",
    async (target) => {
      const user = setupUser();
      const onToggleItem = renderTable();

      await user.click(
        target === "checkbox"
          ? screen.getByRole("checkbox")
          : screen.getByText("notes.txt")
      );

      expect(onToggleItem).toHaveBeenCalledTimes(1);
    }
  );
});
