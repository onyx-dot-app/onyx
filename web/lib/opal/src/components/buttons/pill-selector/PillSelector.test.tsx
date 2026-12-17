import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { PillSelector } from "@opal/components";
import { SvgCode, SvgEye } from "@opal/icons";

const options = [
  { value: "preview", label: "Preview", icon: SvgEye },
  { value: "source", label: "Source", icon: SvgCode },
] as const;

it("keeps the pressed button in sync with the controlled value", async () => {
  const user = userEvent.setup();
  const props = { "aria-label": "Mode", options, onChange: jest.fn() };
  const { rerender } = render(<PillSelector {...props} value={null} />);
  expect(screen.getByRole("group", { name: "Mode" })).toBeVisible();
  expect(screen.queryByRole("button", { pressed: true })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Source" }));
  expect(props.onChange).toHaveBeenCalledWith("source");
  expect(screen.queryByRole("button", { pressed: true })).toBeNull();
  rerender(<PillSelector {...props} value="source" showLabels />);
  expect(screen.getByRole("button", { pressed: true })).toHaveTextContent(
    "Source"
  );
});

it("disables individual options or the whole group", () => {
  const props = {
    "aria-label": "Mode",
    options: [options[0], { ...options[1], disabled: true }],
    onChange: jest.fn(),
  };
  const { rerender } = render(<PillSelector {...props} value="preview" />);
  expect(screen.getByRole("button", { name: "Source" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Preview" })).toBeEnabled();
  rerender(<PillSelector {...props} value="preview" disabled />);
  expect(screen.getByRole("button", { name: "Preview" })).toBeDisabled();
});

it("shows only the selected label in read-only mode", () => {
  render(
    <PillSelector
      aria-label="Mode"
      options={options}
      value="preview"
      readOnly
    />
  );
  expect(screen.getByText("Preview")).toBeVisible();
  expect(screen.queryByText("Source")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});
