import { render, screen, setupUser } from "@tests/setup/test-utils";
import { SearchableTable, type TableColumn } from "@opal/components";

interface Row {
  id: string;
  name: string;
}

const ROWS: Row[] = ["a", "b"].map((id) => ({ id, name: `Row ${id}` }));
const COLUMNS: TableColumn<Row>[] = [
  { kind: "data", field: "name", title: "Name" },
];

test("renders the bar slots above the rows and reports each typed search", async () => {
  const onChange = jest.fn();
  render(
    <SearchableTable
      items={ROWS}
      columns={COLUMNS}
      getRowId={(row) => row.id}
      search={{ value: "", onChange, placeholder: "Search rows" }}
      summary={<span>2 selected</span>}
      filters={[
        <button key="filter" type="button">
          Filter
        </button>,
      ]}
      actions={<button type="button">Act</button>}
    />
  );

  const search = screen.getByRole("searchbox", { name: "Search rows" });
  expect(screen.getByText("2 selected")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Filter" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Act" })).toBeInTheDocument();
  expect(screen.getAllByText(/^Row /)).toHaveLength(2);

  await setupUser().type(search, "b");
  expect(onChange).toHaveBeenLastCalledWith("b");
});

/** The row of the bar: the nearest element that holds both the search field
 * and a filter. */
function barOf(search: HTMLElement, filter: HTMLElement): HTMLElement {
  let bar = search.parentElement;
  while (bar && !bar.contains(filter)) bar = bar.parentElement;
  if (!bar) throw new Error("No bar");
  return bar;
}

test("the search starts the bar, then the filters in one row, then the summary and the actions at the end", () => {
  render(
    <SearchableTable
      items={ROWS}
      columns={COLUMNS}
      getRowId={(row) => row.id}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search rows" }}
      summary={<span>2 selected</span>}
      filters={[
        <button key="source" type="button">
          Source
        </button>,
        false,
        <button key="group" type="button">
          Group
        </button>,
      ]}
      actions={<button type="button">Act</button>}
    />
  );

  const search = screen.getByRole("searchbox", { name: "Search rows" });
  const bar = barOf(search, screen.getByRole("button", { name: "Source" }));
  const [first, source, group, end] = Array.from(bar.children);
  expect(first).toContainElement(search);
  // Each filter has its own box, side by side in the bar's row.
  for (const [box, name] of [
    [source, "Source"],
    [group, "Group"],
  ] as const) {
    expect(box).toHaveStyle({ flexBasis: "12rem" });
    expect(box).toContainElement(screen.getByRole("button", { name }));
  }
  expect(end).toContainElement(screen.getByText("2 selected"));
  expect(end).toContainElement(screen.getByRole("button", { name: "Act" }));
  expect(bar.children).toHaveLength(4);
  // A wrapped line starts at the left edge, as the first line does.
  expect(bar).toHaveClass("justify-start");
});

test("selecting rows does not move the search or the filters", () => {
  const bar = (summary: boolean) => (
    <SearchableTable
      items={ROWS}
      columns={COLUMNS}
      getRowId={(row) => row.id}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search rows" }}
      filters={[
        <button key="filter" type="button">
          Filter
        </button>,
      ]}
      summary={summary && <span>2 selected</span>}
      actions={summary && <button type="button">Act</button>}
    />
  );
  const { rerender } = render(bar(false));
  const row = barOf(
    screen.getByRole("searchbox", { name: "Search rows" }),
    screen.getByRole("button", { name: "Filter" })
  );
  const before = Array.from(row.children);
  const end = before[2];
  expect(before).toHaveLength(3);
  expect(end).toBeEmptyDOMElement();

  rerender(bar(true));
  const after = Array.from(row.children);
  // The same boxes, in the same places, with the same styles: the count and
  // the actions fill the box at the end.
  expect(after).toEqual(before);
  after.forEach((box, index) =>
    expect(box.getAttribute("style")).toBe(before[index]?.getAttribute("style"))
  );
  expect(end).toContainElement(screen.getByText("2 selected"));
  expect(after[0]).toContainElement(
    screen.getByRole("searchbox", { name: "Search rows" })
  );
});

test("a read-only search does not report typing", async () => {
  const onChange = jest.fn();
  render(
    <SearchableTable
      items={ROWS}
      columns={COLUMNS}
      getRowId={(row) => row.id}
      search={{
        value: "",
        onChange,
        placeholder: "Search rows",
        readOnly: true,
      }}
    />
  );

  await setupUser().type(
    screen.getByRole("searchbox", { name: "Search rows" }),
    "b"
  );
  expect(onChange).not.toHaveBeenCalled();
});

test("Enter in the search does not submit the form around the table", async () => {
  const onSubmit = jest.fn((event: React.FormEvent) => event.preventDefault());
  render(
    <form onSubmit={onSubmit}>
      <SearchableTable
        items={ROWS}
        columns={COLUMNS}
        getRowId={(row) => row.id}
        search={{ value: "", onChange: jest.fn(), placeholder: "Search rows" }}
      />
      <button type="submit">Save</button>
    </form>
  );

  await setupUser().type(
    screen.getByRole("searchbox", { name: "Search rows" }),
    "b{Enter}"
  );
  expect(onSubmit).not.toHaveBeenCalled();
});

test("with no search, filters, summary or actions the table has no bar and no divider", () => {
  const { container } = render(
    <SearchableTable
      label="Rows"
      items={ROWS}
      columns={COLUMNS}
      getRowId={(row) => row.id}
      // What a caller passes while nothing is selected.
      filters={[false]}
      summary={false}
      actions={null}
    />
  );

  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  expect(container.querySelector(".opal-divider")).not.toBeInTheDocument();
  expect(screen.getAllByText(/^Row /)).toHaveLength(2);
  // The table is all that the component holds.
  const table = screen.getByRole("table", { name: "Rows" });
  expect(container.firstElementChild?.children).toHaveLength(1);
  expect(container.firstElementChild).toContainElement(table);
});

test("with no search the bar starts with the filters and keeps the summary and the actions", () => {
  const { container } = render(
    <SearchableTable
      items={ROWS}
      columns={COLUMNS}
      getRowId={(row) => row.id}
      filters={[
        <button key="filter" type="button">
          Filter
        </button>,
      ]}
      summary={<span>2 selected</span>}
      actions={<button type="button">Act</button>}
    />
  );

  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  expect(container.querySelector(".opal-divider")).toBeInTheDocument();
  const filter = screen.getByRole("button", { name: "Filter" });
  const bar = barOf(filter, screen.getByText("2 selected"));
  const [first, end] = Array.from(bar.children);
  expect(first).toContainElement(filter);
  expect(first).toHaveStyle({ flexBasis: "12rem" });
  expect(end).toContainElement(screen.getByRole("button", { name: "Act" }));
  expect(bar.children).toHaveLength(2);
});

test("the table keeps its page when the bar shows", async () => {
  const rows: Row[] = Array.from({ length: 12 }, (_, index) => ({
    id: String(index),
    name: `Row ${index}`,
  }));
  const table = (summary: boolean) => (
    <SearchableTable
      items={rows}
      columns={COLUMNS}
      getRowId={(row) => row.id}
      pageSize={10}
      summary={summary && <span>2 selected</span>}
    />
  );
  const { rerender } = render(table(false));
  await setupUser().click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("Row 11")).toBeInTheDocument();

  rerender(table(true));
  expect(screen.getByText("2 selected")).toBeInTheDocument();
  expect(screen.getByText("Row 11")).toBeInTheDocument();
  expect(screen.queryByText("Row 0")).not.toBeInTheDocument();
});
