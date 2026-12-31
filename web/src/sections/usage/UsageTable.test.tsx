import { fireEvent, render, screen } from "@tests/setup/test-utils";
import { SvgUser } from "@opal/icons";
import UsageTable from "@/sections/usage/UsageTable";

test("opens a row from the keyboard", () => {
  const onRowClick = jest.fn();
  const row = {
    id: "ada@example.com",
    name: "ada@example.com",
    cost_cents: 25,
    total_tokens: 1_200,
    input_tokens: 1_000,
    output_tokens: 200,
  };

  render(
    <UsageTable
      rows={[row]}
      nameHeader="User"
      icon={() => SvgUser}
      empty={{ title: "No usage", description: "Usage shows here" }}
      onRowClick={onRowClick}
      getRowLabel={(item) => `View usage details for ${item.id}`}
    />
  );

  const tableRow = screen.getByRole("row", {
    name: "View usage details for ada@example.com",
  });

  expect(
    screen.getByRole("columnheader", { name: "Tokens" })
  ).toBeInTheDocument();

  tableRow.focus();
  fireEvent.keyDown(tableRow, { key: "Enter" });

  expect(onRowClick).toHaveBeenCalledWith(row);
});

test("shows a card in place of the table when the period has no usage", () => {
  render(
    <UsageTable
      rows={[]}
      nameHeader="User"
      icon={() => SvgUser}
      empty={{ title: "No usage", description: "Usage shows here" }}
    />
  );

  expect(screen.getByText("No usage")).toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});
