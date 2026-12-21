import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { InputChoice, ReadOnlyRegion } from "@opal/components";
import { SvgCode, SvgEye } from "@opal/icons";

const options = [
  { value: "preview", label: "Preview", icon: SvgEye },
  { value: "source", label: "Source", icon: SvgCode },
] as const;

it("keeps the pressed button in sync with the controlled value", async () => {
  const user = userEvent.setup();
  const props = { label: "Mode", options, onValueChange: jest.fn() };
  const { rerender } = render(<InputChoice {...props} value={null} iconOnly />);
  expect(screen.getByRole("group", { name: "Mode" })).toBeVisible();
  expect(screen.queryByRole("button", { pressed: true })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Source" }));
  expect(props.onValueChange).toHaveBeenCalledWith("source");
  expect(screen.queryByRole("button", { pressed: true })).toBeNull();
  rerender(<InputChoice {...props} value="source" />);
  expect(screen.getByRole("button", { pressed: true })).toHaveTextContent(
    "Source"
  );
});

it("disables individual options or the whole group", () => {
  const props = {
    label: "Mode",
    options: [options[0], { ...options[1], disabled: true }],
    onValueChange: jest.fn(),
  };
  const { rerender } = render(<InputChoice {...props} value="preview" />);
  expect(screen.getByRole("button", { name: "Source" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Preview" })).toBeEnabled();
  rerender(<InputChoice {...props} value="preview" disabled />);
  expect(screen.getByRole("button", { name: "Preview" })).toBeDisabled();
});

it("shows only the selected label in read-only mode", () => {
  render(
    <InputChoice label="Mode" options={options} value="preview" readOnly />
  );
  expect(screen.getByText("Preview")).toBeVisible();
  expect(screen.queryByText("Source")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});

it("keeps view choices usable in a read-only region", () => {
  const props = { label: "Mode", options, onValueChange: jest.fn() };
  const { rerender } = render(
    <ReadOnlyRegion readable>
      <InputChoice {...props} value="preview" />
    </ReadOnlyRegion>
  );
  expect(screen.getByRole("button", { name: "Source" })).toBeDisabled();
  rerender(
    <ReadOnlyRegion readable>
      <InputChoice {...props} value="preview" readingAid />
    </ReadOnlyRegion>
  );
  expect(screen.getByRole("button", { name: "Source" })).toBeEnabled();
});

it("shows text when an option has no icon", () => {
  render(
    <InputChoice
      label="Density"
      options={[
        { value: "compact", label: "Compact" },
        { value: "wide", label: "Wide" },
      ]}
      value="compact"
      onValueChange={jest.fn()}
      iconOnly
    />
  );
  expect(screen.getByRole("button", { pressed: true })).toHaveTextContent(
    "Compact"
  );
});
