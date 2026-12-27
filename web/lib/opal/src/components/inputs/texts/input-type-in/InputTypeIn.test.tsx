import { useState } from "react";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import { InputTypeIn } from "@opal/components";

function ClearableField() {
  const [value, setValue] = useState("query");
  return (
    <InputTypeIn
      clearButton
      aria-label="Search"
      value={value}
      onChange={(event) => setValue(event.target.value)}
    />
  );
}

it("clears from the keyboard and keeps focus in the field", async () => {
  const user = setupUser();
  render(<ClearableField />);
  const field = screen.getByRole("textbox", { name: "Search" });
  await user.click(field);
  await user.tab();
  expect(screen.getByRole("button", { name: "Clear" })).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(field).toHaveValue("");
  expect(field).toHaveFocus();
});

it("Escape on a control beside the field returns focus to the field", async () => {
  const user = setupUser();
  render(<ClearableField />);
  const field = screen.getByRole("textbox", { name: "Search" });
  await user.click(field);
  await user.tab();
  expect(screen.getByRole("button", { name: "Clear" })).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(field).toHaveFocus();
  expect(field).toHaveValue("query");
});

it("renders a native search field with the search icon", () => {
  render(<InputTypeIn icon="search" aria-label="Search" />);
  expect(screen.getByRole("searchbox", { name: "Search" })).toHaveAttribute(
    "type",
    "search"
  );
});

it("keeps the search type when a caller passes type with the search icon", () => {
  render(<InputTypeIn icon="search" type="text" aria-label="Search" />);
  expect(screen.getByRole("searchbox", { name: "Search" })).toHaveAttribute(
    "type",
    "search"
  );
});

it.each([
  ["lg", "main-ui"],
  ["md", "secondary"],
] as const)(
  "size %s sets the field's size and a %s icon slot",
  (size, iconSize) => {
    render(<InputTypeIn size={size} icon="search" aria-label="Search" />);
    const field = screen.getByRole("searchbox", { name: "Search" });
    expect(field.closest(".opal-input")).toHaveAttribute("data-size", size);
    expect(
      field.closest(".opal-input")?.querySelector(".opal-icon-container")
    ).toHaveAttribute("data-size", iconSize);
  }
);

it("a monospace field marks its value for the monospace font", () => {
  render(
    <>
      <InputTypeIn variant="readOnly" monospace aria-label="URI" value="x" />
      <InputTypeIn variant="readOnly" aria-label="Name" value="y" />
    </>
  );
  expect(screen.getByRole("textbox", { name: "URI" })).toHaveAttribute(
    "data-font",
    "mono"
  );
  expect(screen.getByRole("textbox", { name: "Name" })).not.toHaveAttribute(
    "data-font"
  );
});
