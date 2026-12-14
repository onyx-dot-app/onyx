import { render, screen, setupUser } from "@tests/setup/test-utils";
import MemoryFileTree from "@/sections/settings/MemoryFileTree";

test("files group under folders that open and close", async () => {
  const user = setupUser();
  const onSelect = jest.fn();
  render(
    <MemoryFileTree
      paths={["people/dana.md", "people/sam.md", "travel.md"]}
      selected="travel.md"
      onSelect={onSelect}
    />
  );
  // A folder without the selected file starts closed.
  expect(screen.queryByText("dana.md")).not.toBeInTheDocument();
  await user.click(screen.getByText("people"));
  await user.click(screen.getByText("dana.md"));
  expect(onSelect).toHaveBeenCalledWith("people/dana.md");
});

test("the selected file's folder is open", () => {
  render(
    <MemoryFileTree
      paths={["people/dana.md", "travel.md"]}
      selected="people/dana.md"
      onSelect={jest.fn()}
    />
  );
  expect(screen.getByText("dana.md")).toBeInTheDocument();
});
