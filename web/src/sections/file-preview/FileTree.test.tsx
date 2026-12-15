import { render, screen, setupUser } from "@tests/setup/test-utils";
import FileTree from "@/sections/file-preview/FileTree";

test("files group under folders that open and close", async () => {
  const user = setupUser();
  const onSelect = jest.fn();
  render(
    <FileTree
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
    <FileTree
      paths={["people/dana.md", "travel.md"]}
      selected="people/dana.md"
      onSelect={jest.fn()}
    />
  );
  expect(screen.getByText("dana.md")).toBeInTheDocument();
});

test("with openAll every folder starts open, and a file shows its note", async () => {
  const user = setupUser();
  render(
    <FileTree
      paths={["skills/plan/SKILL.md", "skills/plan/notes.md", "README.md"]}
      selected="README.md"
      onSelect={jest.fn()}
      openAll
      describe={(path) => (path.endsWith("notes.md") ? "Modified" : undefined)}
    />
  );
  expect(screen.getByRole("button", { name: "plan" })).toHaveAttribute(
    "aria-expanded",
    "true"
  );
  expect(screen.getByRole("button", { name: /notes\.md/ })).toHaveTextContent(
    "Modified"
  );

  await user.click(screen.getByRole("button", { name: "skills" }));
  expect(screen.queryByText("SKILL.md")).not.toBeInTheDocument();
});
