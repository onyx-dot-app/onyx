import { readFileSync } from "fs";
import { join } from "path";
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

test("Left on an item moves focus to its own folder, not an earlier folder at that level", async () => {
  const user = userEvent.setup();
  render(
    <FileTree
      aria-label="Files"
      paths={["docs/guides/setup.md", "docs/notes/todo.md"]}
      selected="docs/notes/todo.md"
      onSelect={jest.fn()}
    />
  );
  act(() => screen.getByRole("treeitem", { name: "todo.md" }).focus());
  await user.keyboard("{ArrowLeft}");
  expect(screen.getByRole("treeitem", { name: "notes" })).toHaveFocus();
});

test("a file name with a line break stays one file", async () => {
  const user = userEvent.setup();
  const onSelect = jest.fn();
  render(
    <FileTree
      aria-label="Files"
      paths={["SKILL.md", "notes\nextra.md"]}
      selected="SKILL.md"
      onSelect={onSelect}
    />
  );
  expect(screen.getAllByRole("treeitem")).toHaveLength(2);
  await user.click(screen.getByRole("treeitem", { name: /notes/ }));
  expect(onSelect).toHaveBeenCalledWith("notes\nextra.md");
});

test("a folder closed from the keyboard keeps the Tab stop", async () => {
  const user = userEvent.setup();
  render(
    <FileTree
      aria-label="Files"
      paths={many}
      selected="home.md"
      onSelect={jest.fn()}
    />
  );
  const folder = screen.getByRole("treeitem", { name: "travel" });
  act(() => folder.focus());
  await user.keyboard("{ArrowRight}");
  await user.keyboard("{ArrowLeft}");
  expect(folder).toHaveAttribute("aria-expanded", "false");
  expect(folder).toHaveAttribute("tabindex", "0");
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

test("a file shows the line that describes it under its name", () => {
  render(
    <FileTree
      aria-label="Files"
      paths={["notes.md", "scripts/lint.py"]}
      selected="notes.md"
      onSelect={jest.fn()}
      describe={(path) => (path === "scripts/lint.py" ? "Modified" : undefined)}
    />
  );
  expect(screen.getByRole("treeitem", { name: /lint\.py/ })).toHaveTextContent(
    "Modified"
  );
  expect(screen.getByRole("treeitem", { name: "notes.md" })).toHaveTextContent(
    /^notes\.md$/
  );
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

test("keyboard focus on the open file draws a ring over its highlight", async () => {
  // jsdom matches selectors but does not cascade, so the test finds the last
  // outline that a rule in the row's styles gives the focused row.
  const style = document.createElement("style");
  style.textContent = readFileSync(
    join(__dirname, "../../core/interactive/stateful/styles.css"),
    "utf8"
  );
  document.head.appendChild(style);
  const user = userEvent.setup();
  render(
    <FileTree
      aria-label="Files"
      paths={["a.md", "b.md"]}
      selected="a.md"
      onSelect={jest.fn()}
    />
  );
  await user.tab();
  const row = screen.getByRole("treeitem", { name: "a.md" });
  expect(row).toHaveFocus();
  const outlines = Array.from(style.sheet?.cssRules ?? [])
    .filter(
      (rule): rule is CSSStyleRule =>
        rule instanceof CSSStyleRule && row.matches(rule.selectorText)
    )
    .map((rule) => /outline:\s*([^;]+)/.exec(rule.style.cssText)?.[1])
    .filter((outline) => outline !== undefined);
  style.remove();
  expect(outlines.at(-1)).toMatch(/solid/);
});
