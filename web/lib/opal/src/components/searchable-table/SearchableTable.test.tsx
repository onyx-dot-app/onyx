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
