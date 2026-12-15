import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { FileTree } from "@opal/components/file-tree/components";

const many = [
  "people/dana.md",
  "people/sam.md",
  ...Array.from({ length: 9 }, (_, index) => `travel/trip-${index}.md`),
  "home.md",
];

test("a tree with few files opens every folder", () => {
  render(
    <FileTree
      aria-label="Files"
      paths={["people/dana.md", "people/sam.md", "travel.md"]}
      selected="travel.md"
      onSelect={jest.fn()}
    />
  );
  expect(screen.getByRole("treeitem", { name: "dana.md" })).toBeVisible();
});

test("a larger tree opens only the selected file's folders, and a click opens another", async () => {
  const user = userEvent.setup();
  const onSelect = jest.fn();
  render(
    <FileTree
      aria-label="Files"
      paths={many}
      selected="people/dana.md"
      onSelect={onSelect}
    />
  );
  expect(screen.getByRole("treeitem", { name: "dana.md" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  expect(
    screen.queryByRole("treeitem", { name: "trip-0.md" })
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("treeitem", { name: "travel" }));
  await user.click(screen.getByRole("treeitem", { name: "trip-0.md" }));
  expect(onSelect).toHaveBeenCalledWith("travel/trip-0.md");
});

test("in a right-to-left page, Left opens a folder and Right closes it", async () => {
  const user = userEvent.setup();
  render(
    <div dir="rtl" style={{ direction: "rtl" }}>
      <FileTree
        aria-label="Files"
        paths={many}
        selected="home.md"
        onSelect={jest.fn()}
      />
    </div>
  );
  const folder = screen.getByRole("treeitem", { name: "travel" });
  act(() => folder.focus());
  await user.keyboard("{ArrowLeft}");
  expect(folder).toHaveAttribute("aria-expanded", "true");
  await user.keyboard("{ArrowRight}");
  expect(folder).toHaveAttribute("aria-expanded", "false");
});

test("a pinned top-level file comes first, and a file of that name in a folder keeps its place", () => {
  render(
    <FileTree
      aria-label="Files"
      paths={["notes.md", "SKILL.md", "scripts/SKILL.md", "scripts/lint.py"]}
      selected="SKILL.md"
      onSelect={jest.fn()}
      pinned="SKILL.md"
    />
  );
  expect(
    screen
      .getAllByRole("treeitem")
      .map((item) => [item.getAttribute("aria-level"), item.textContent])
  ).toEqual([
    ["1", "SKILL.md"],
    ["1", "scripts"],
    ["2", "lint.py"],
    ["2", "SKILL.md"],
    ["1", "notes.md"],
  ]);
});

test("an open folder's row owns the group of its items", () => {
  render(
    <FileTree
      aria-label="Files"
      paths={["people/dana.md", "home.md"]}
      selected="home.md"
      onSelect={jest.fn()}
    />
  );
  const folder = screen.getByRole("treeitem", { name: "people" });
  const group = screen.getByRole("group");
  expect(group.id).not.toBe("");
  expect(folder).toHaveAttribute("aria-owns", group.id);
  expect(group).toContainElement(
    screen.getByRole("treeitem", { name: "dana.md" })
  );
});

test("adding files past the few-files count leaves the folders the user did not touch open", () => {
  const props = {
    "aria-label": "Files",
    selected: "home.md",
    onSelect: jest.fn(),
  };
  const { rerender } = render(
    <FileTree {...props} paths={["people/dana.md", "home.md"]} />
  );
  expect(screen.getByRole("treeitem", { name: "people" })).toHaveAttribute(
    "aria-expanded",
    "true"
  );
  rerender(<FileTree {...props} paths={many} />);
  expect(screen.getByRole("treeitem", { name: "people" })).toHaveAttribute(
    "aria-expanded",
    "true"
  );
});

test("a render with the same paths in a new array does not sort the tree again", () => {
  const props = {
    "aria-label": "Files",
    selected: "home.md",
    onSelect: jest.fn(),
  };
  const { rerender } = render(<FileTree {...props} paths={[...many]} />);
  const sort = jest.spyOn(Array.prototype, "sort");
  rerender(<FileTree {...props} paths={[...many]} />);
  expect(sort).not.toHaveBeenCalled();
  sort.mockRestore();
});
