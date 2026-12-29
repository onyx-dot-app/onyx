import { DirectionProvider } from "@radix-ui/react-direction";
import { fireEvent, render, screen, within } from "@tests/setup/test-utils";
import {
  alignsEnd,
  cellPosition,
  columnLetter,
  displayValue,
  SpreadsheetPreview,
} from "@/sections/file-preview/SpreadsheetPreview";
import { SPREADSHEET_PREVIEW_LIMITS } from "@/lib/csv";

const CSV =
  "Region,Start date,Revenue,Notes\nNorth,2026-07-01 00:00:00,1620.5,First\nSouth,2026-07-02 09:30:00,-74,Second\n";

function renderSheet() {
  render(
    <SpreadsheetPreview
      sheets={[{ name: "Budget", csv: CSV, truncated: false }]}
      variant="page"
    />
  );
  return screen.getByRole("grid", { name: "Budget" });
}

function addressBar() {
  return {
    address: screen.getByLabelText("Cell address"),
    value: screen.getByLabelText("Cell value"),
  };
}

test("column letters run A to Z, then AA", () => {
  expect([0, 1, 25, 26, 27, 51, 52, 701, 702].map(columnLetter)).toEqual([
    "A",
    "B",
    "Z",
    "AA",
    "AB",
    "AZ",
    "BA",
    "ZZ",
    "AAA",
  ]);
});

test("an address gives its row and column", () => {
  expect(cellPosition("A1")).toEqual({ row: 0, column: 0 });
  expect(cellPosition("K2")).toEqual({ row: 1, column: 10 });
  expect(cellPosition("AA10")).toEqual({ row: 9, column: 26 });
  for (const text of ["", "A0", "a1", "1A", "A1:B2"])
    expect(cellPosition(text)).toBeNull();
});

test("a formula cell shows its value, and the bar shows its formula", () => {
  render(
    <SpreadsheetPreview
      sheets={[
        {
          name: "Analysis",
          csv: "Region,Units\nNorth,6117\n",
          truncated: false,
          formulas: { B2: "=SUMIF('Q3 Budget'!$A:$A,A2,'Q3 Budget'!$D:$D)" },
        },
      ]}
      variant="page"
    />
  );
  const grid = screen.getByRole("grid", { name: "Analysis" });
  const bar = addressBar();

  fireEvent.mouseDown(within(grid).getByText("6117"));
  expect(bar.address).toHaveTextContent("B2");
  expect(bar.value).toHaveTextContent(
    "=SUMIF('Q3 Budget'!$A:$A,A2,'Q3 Budget'!$D:$D)"
  );

  fireEvent.mouseDown(within(grid).getByText("North"));
  expect(bar.value).toHaveTextContent("North");
});

test("a formula past the last value still has its cell", () => {
  render(
    <SpreadsheetPreview
      sheets={[
        {
          name: "Analysis",
          csv: "Region\nNorth\n",
          truncated: false,
          formulas: { C3: "=A2" },
        },
      ]}
      variant="page"
    />
  );
  expect(screen.getByText("3 rows · 3 columns")).toBeInTheDocument();
});

test("a formula past a cut adds no empty rows", () => {
  render(
    <SpreadsheetPreview
      sheets={[
        {
          name: "Long",
          csv: "Region,Units\nNorth,1\n",
          truncated: true,
          formulas: { B9: "=B2" },
        },
      ]}
      variant="page"
    />
  );
  expect(screen.getByText("2 rows · 2 columns")).toBeInTheDocument();
});

test("a formula past the column limit marks the sheet as cut", () => {
  render(
    <SpreadsheetPreview
      sheets={[
        { name: "Far", csv: "", truncated: false, formulas: { CW1: "=1+1" } },
      ]}
      variant="page"
    />
  );
  expect(screen.getByRole("status")).toHaveTextContent("Preview limited to");
});

test("a date at midnight shows without its time", () => {
  expect(displayValue("2026-07-01 00:00:00")).toBe("2026-07-01");
  expect(displayValue("2026-07-01 09:30:00")).toBe("2026-07-01 09:30:00");
  expect(displayValue("Meet at 00:00:00")).toBe("Meet at 00:00:00");
});

test("numbers and dates align to the end, text to the start", () => {
  for (const cell of ["1620.5", "-74", "1,200", "$9.99", "45%", "2026-07-01"])
    expect(alignsEnd(cell)).toBe(true);
  for (const cell of ["North", "", "12 apples", "1.2.3", "-", "$"])
    expect(alignsEnd(cell)).toBe(false);
});

test("the grid frames the cells with column letters and row numbers", () => {
  const grid = renderSheet();

  for (const letter of ["A", "B", "C", "D"])
    expect(within(grid).getByText(letter)).toBeInTheDocument();
  for (const row of ["1", "2", "3"])
    expect(within(grid).getByText(row)).toBeInTheDocument();
  expect(within(grid).getByText("2026-07-01")).toBeInTheDocument();
  expect(within(grid).getByLabelText("1620.5")).toHaveClass("text-end");
  expect(within(grid).getByLabelText("North")).toHaveClass("text-start");
  expect(screen.getByText("3 rows · 4 columns")).toBeInTheDocument();
  // Blank rows fill a short sheet, outside the data
  expect(within(grid).getByText("40")).toBeInTheDocument();
  expect(within(grid).queryByText("41")).toBeNull();
  expect(within(grid).getAllByRole("row")).toHaveLength(3);
});

test("a click selects a cell and the bar shows its address and value", () => {
  const grid = renderSheet();
  const bar = addressBar();
  expect(bar.address).toHaveTextContent("A1");
  expect(bar.value).toHaveTextContent("Region");

  fireEvent.mouseDown(within(grid).getByText("Second"));

  expect(bar.address).toHaveTextContent("D3");
  expect(bar.value).toHaveTextContent("Second");
  // One live region holds both, so a move to an empty cell is announced too.
  const live = bar.address.closest("[aria-live=polite]");
  expect(live).toContainElement(bar.value);
});

test("the arrow keys, Enter and Tab move the selection within the sheet", () => {
  const grid = renderSheet();
  const bar = addressBar();

  fireEvent.keyDown(grid, { key: "ArrowDown" });
  fireEvent.keyDown(grid, { key: "ArrowRight" });
  expect(bar.address).toHaveTextContent("B2");
  expect(bar.value).toHaveTextContent("2026-07-01");

  fireEvent.keyDown(grid, { key: "Enter" });
  fireEvent.keyDown(grid, { key: "Tab" });
  expect(bar.address).toHaveTextContent("C3");
  expect(bar.value).toHaveTextContent("-74");

  fireEvent.keyDown(grid, { key: "ArrowDown" });
  fireEvent.keyDown(grid, { key: "ArrowLeft", shiftKey: false });
  fireEvent.keyDown(grid, { key: "ArrowLeft" });
  fireEvent.keyDown(grid, { key: "ArrowLeft" });
  fireEvent.keyDown(grid, { key: "ArrowLeft" });
  expect(bar.address).toHaveTextContent("A3");
});

test("the left arrow moves to the next column in a right-to-left layout", () => {
  render(
    <DirectionProvider dir="rtl">
      <SpreadsheetPreview
        sheets={[{ name: "Budget", csv: CSV, truncated: false }]}
        variant="page"
      />
    </DirectionProvider>
  );
  const grid = screen.getByRole("grid", { name: "Budget" });

  fireEvent.keyDown(grid, { key: "ArrowLeft" });
  expect(addressBar().address).toHaveTextContent("B1");
  fireEvent.keyDown(grid, { key: "ArrowRight" });
  expect(addressBar().address).toHaveTextContent("A1");
});

test("copy gives the selected cell's value", () => {
  const grid = renderSheet();
  fireEvent.mouseDown(within(grid).getByText("1620.5"));
  const setData = jest.fn();

  fireEvent.copy(grid, { clipboardData: { setData } });

  expect(setData).toHaveBeenCalledWith("text/plain", "1620.5");
});

test("another sheet starts with its first cell selected", () => {
  render(
    <SpreadsheetPreview
      sheets={[
        { name: "Budget", csv: CSV, truncated: false },
        { name: "Summary", csv: "Metric,Value\nTotal,12\n", truncated: false },
      ]}
    />
  );
  fireEvent.mouseDown(screen.getByText("Second"));
  screen.getByRole("grid", { name: "Budget" }).scrollLeft = 200;

  fireEvent.mouseDown(screen.getByRole("tab", { name: "Summary" }));

  expect(screen.getByRole("grid", { name: "Summary" }).scrollLeft).toBe(0);
  expect(addressBar().address).toHaveTextContent("A1");
  expect(addressBar().value).toHaveTextContent("Metric");
});

test("a sparse sheet draws no more cells than the preview limit", () => {
  const wide = Array.from({ length: 100 }, (_, index) => `h${index}`).join(",");
  const csv = [wide, ...Array.from({ length: 999 }, (_, i) => `r${i}`)].join(
    "\n"
  );
  render(
    <SpreadsheetPreview
      sheets={[{ name: "Sparse", csv, truncated: false }]}
      variant="page"
    />
  );
  const grid = screen.getByRole("grid", { name: "Sparse" });

  expect(grid.querySelectorAll("[data-cell]").length).toBeLessThanOrEqual(
    SPREADSHEET_PREVIEW_LIMITS.maxCells
  );
  expect(within(grid).getByRole("status")).toHaveTextContent(
    "Preview limited to"
  );
});

test("the bar shows a long value in full in a tooltip", async () => {
  const long = "A long note that the bar cuts to one line. ".repeat(10).trim();
  render(
    <SpreadsheetPreview
      sheets={[{ name: "Notes", csv: `${long}\n`, truncated: false }]}
      variant="page"
    />
  );
  const shown = within(addressBar().value).getByText(long);
  jest.spyOn(shown, "scrollWidth", "get").mockReturnValue(1000);
  jest.spyOn(shown, "clientWidth", "get").mockReturnValue(100);

  fireEvent.pointerEnter(shown);
  fireEvent.focus(shown);

  expect(await screen.findByRole("tooltip")).toHaveTextContent(long);
});
