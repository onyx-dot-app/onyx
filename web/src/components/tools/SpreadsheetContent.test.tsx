import { render, screen, within } from "@tests/setup/test-utils";
import { ChatFileType } from "@/app/app/types";
import { fetchChatFile } from "@/lib/chat/svc";
import SpreadsheetContent from "./SpreadsheetContent";

jest.mock("@/lib/chat/svc", () => ({
  ...jest.requireActual("@/lib/chat/svc"),
  fetchChatFile: jest.fn(),
}));

async function renderSpreadsheet(
  id: string,
  body: string,
  contentType: string
) {
  jest
    .mocked(fetchChatFile)
    .mockResolvedValueOnce(
      new Response(body, { headers: { "Content-Type": contentType } })
    );
  render(
    <SpreadsheetContent
      fileDescriptor={{ id, name: "example.csv", type: ChatFileType.TABULAR }}
    />
  );
  const table = await screen.findByRole("table");
  return within(table).getAllByRole("row");
}

test("shows data in CSV columns beyond the header width", async () => {
  const rows = await renderSpreadsheet(
    "csv-wide-data",
    "a,b\n1,2,3\n4",
    "text/csv"
  );
  expect(fetchChatFile).toHaveBeenCalledWith("csv-wide-data", "parsed");
  expect(
    within(rows[0]!)
      .getAllByRole("columnheader")
      .map((cell) => cell.textContent)
  ).toEqual(["a", "b", ""]);
  expect(
    within(rows[1]!)
      .getAllByRole("cell")
      .map((cell) => cell.textContent)
  ).toEqual(["1", "2", "3"]);
  expect(within(rows[2]!).getByRole("cell")).toHaveTextContent("4");
  expect(rows[2]!.querySelector('td[aria-hidden="true"]')).toHaveAttribute(
    "colspan",
    "2"
  );
});

test("preserves equal-width rows and empty cells", async () => {
  const rows = await renderSpreadsheet(
    "csv-equal-width",
    "a,b\n1,2\n,4\n5,",
    "text/csv"
  );
  expect(
    within(rows[0]!)
      .getAllByRole("columnheader")
      .map((cell) => cell.textContent)
  ).toEqual(["a", "b"]);
  expect(
    rows.slice(1).map((row) =>
      within(row)
        .getAllByRole("cell")
        .map((cell) => cell.textContent)
    )
  ).toEqual([
    ["1", "2"],
    ["", "4"],
    ["5", ""],
  ]);
});

test("spans the displayed width with a truncated sheet notice", async () => {
  const rows = await renderSpreadsheet(
    "sheet-wide-data",
    JSON.stringify({
      sheets: [{ name: "Report", csv: "a,b\n1,2,3", truncated: true }],
    }),
    "application/json"
  );
  expect(
    within(rows[1]!)
      .getAllByRole("cell")
      .map((cell) => cell.textContent)
  ).toEqual(["1", "2", "3"]);
  expect(within(rows[2]!).getByRole("cell")).toHaveAttribute("colspan", "3");
});

test("does not expand each short row into individual padding cells", async () => {
  const wideRow = Array.from({ length: 100 }, (_, index) => index).join(",");
  const rows = await renderSpreadsheet(
    "csv-ragged-wide",
    ["header", wideRow, "short"].join("\n"),
    "text/csv"
  );
  expect(within(rows[0]!).getAllByRole("columnheader")).toHaveLength(100);
  expect(within(rows[1]!).getAllByRole("cell")).toHaveLength(100);
  expect(rows[2]!.querySelectorAll("td")).toHaveLength(2);
  expect(rows[2]!.querySelector('td[aria-hidden="true"]')).toHaveAttribute(
    "colspan",
    "99"
  );
});
