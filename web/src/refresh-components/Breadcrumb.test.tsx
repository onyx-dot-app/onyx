import { render, screen, setupUser } from "@tests/setup/test-utils";
import { markdown } from "@opal/utils";
import Breadcrumb, { BreadcrumbItem } from "@/refresh-components/Breadcrumb";

function makeItems(count: number): BreadcrumbItem[] {
  return Array.from({ length: count }, (_, i) => ({
    id: i,
    label: `Item ${i}`,
  }));
}

test("a root-only path shows the root as plain text", () => {
  render(<Breadcrumb items={makeItems(1)} onNavigate={jest.fn()} />);
  expect(screen.getByText("Item 0")).toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("every segment but the last is a link that reports its index", async () => {
  const onNavigate = jest.fn();
  const user = setupUser();
  render(<Breadcrumb items={makeItems(3)} onNavigate={onNavigate} />);

  expect(screen.getAllByRole("button")).toHaveLength(2);
  expect(
    screen.queryByRole("button", { name: "Item 2" })
  ).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Item 1" }));
  expect(onNavigate).toHaveBeenLastCalledWith(1);
  await user.click(screen.getByRole("button", { name: "Item 0" }));
  expect(onNavigate).toHaveBeenLastCalledWith(0);
});

test("three segments below the root do not collapse", () => {
  render(<Breadcrumb items={makeItems(4)} onNavigate={jest.fn()} />);
  expect(screen.queryByText("...")).not.toBeInTheDocument();
  for (let i = 0; i < 4; i++) {
    expect(screen.getByText(`Item ${i}`)).toBeInTheDocument();
  }
});

test("a long path keeps the root and last two segments", async () => {
  const onNavigate = jest.fn();
  const user = setupUser();
  render(<Breadcrumb items={makeItems(6)} onNavigate={onNavigate} />);

  expect(screen.getByText("...")).toBeInTheDocument();
  expect(screen.getByText("Item 0")).toBeInTheDocument();
  for (let i = 1; i <= 3; i++) {
    expect(screen.queryByText(`Item ${i}`)).not.toBeInTheDocument();
  }
  expect(screen.getByText("Item 5")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Item 4" }));
  expect(onNavigate).toHaveBeenCalledWith(4);
});

test("an empty path renders nothing", () => {
  const { container } = render(
    <Breadcrumb items={[]} onNavigate={jest.fn()} />
  );
  expect(container).toBeEmptyDOMElement();
});

test("maxVisibleSegments collapses sooner and keeps the last segment", () => {
  render(
    <Breadcrumb
      items={makeItems(4)}
      onNavigate={jest.fn()}
      maxVisibleSegments={2}
    />
  );
  expect(screen.getByText("...")).toBeInTheDocument();
  expect(screen.getByText("Item 0")).toBeInTheDocument();
  expect(screen.queryByText("Item 1")).not.toBeInTheDocument();
  expect(screen.queryByText("Item 2")).not.toBeInTheDocument();
  expect(screen.getByText("Item 3")).toBeInTheDocument();
});

test("a rich label renders as markdown, with no browser tooltip", () => {
  render(
    <Breadcrumb
      items={[
        { id: 0, label: markdown("**Root**") },
        { id: 1, label: markdown("*Last* item") },
      ]}
      onNavigate={jest.fn()}
    />
  );
  expect(screen.getByRole("button", { name: "Root" })).toBeInTheDocument();
  expect(screen.getByText("Root").tagName).toBe("STRONG");
  const last = screen.getByText("Last").closest("[aria-current='page']");
  expect(last).toHaveTextContent("Last item");
  expect(last).not.toHaveAttribute("title");
});

test("a heading path makes the last segment the page's h1", async () => {
  const onNavigate = jest.fn();
  const user = setupUser();
  render(<Breadcrumb items={makeItems(3)} onNavigate={onNavigate} heading />);

  expect(
    screen.getByRole("heading", { level: 1, name: "Item 2" })
  ).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Item 1" }));
  expect(onNavigate).toHaveBeenLastCalledWith(1);
});
