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
      filters={<button type="button">Filter</button>}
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

test("the search starts the bar and fills it, before the summary and the filters", () => {
  render(
    <SearchableTable
      items={ROWS}
      columns={COLUMNS}
      getRowId={(row) => row.id}
      search={{ value: "", onChange: jest.fn(), placeholder: "Search rows" }}
      summary={<span>2 selected</span>}
      filters={<button type="button">Filter</button>}
    />
  );

  const search = screen.getByRole("searchbox", { name: "Search rows" });
  const follows = (first: Element, second: Element) =>
    Boolean(
      first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING
    );
  const summary = screen.getByText("2 selected");
  expect(follows(search, summary)).toBe(true);
  expect(follows(summary, screen.getByRole("button", { name: "Filter" }))).toBe(
    true
  );
  expect(search.closest('[style*="flex-grow: 1"]')).not.toBeNull();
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
