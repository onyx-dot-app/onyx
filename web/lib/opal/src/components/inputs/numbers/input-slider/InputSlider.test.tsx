import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { InputSlider } from "@opal/components/inputs/numbers/input-slider/components";
import { InputVertical } from "@opal/layouts";

it("changes and commits the value by one step on an arrow key", async () => {
  const user = userEvent.setup();
  const onValueChange = jest.fn();
  const onValueCommit = jest.fn();
  render(
    <InputSlider
      aria-label="zoom"
      value={1}
      min={0}
      max={2}
      step={0.5}
      onValueChange={onValueChange}
      onValueCommit={onValueCommit}
    />
  );

  await user.tab();
  expect(screen.getByRole("slider", { name: "zoom" })).toHaveFocus();
  await user.keyboard("{ArrowRight}");

  expect(onValueChange).toHaveBeenCalledWith(1.5);
  expect(onValueCommit).toHaveBeenCalledWith(1.5);
});

it("is disabled by its row", () => {
  render(
    <InputVertical title="Zoom" disabled>
      <InputSlider
        aria-label="zoom"
        value={1}
        min={0}
        max={2}
        onValueChange={jest.fn()}
      />
    </InputVertical>
  );

  expect(screen.getByRole("slider", { name: "zoom" })).toHaveAttribute(
    "data-disabled"
  );
});

it("moves between the options, past one that is disabled", async () => {
  const user = userEvent.setup();
  const onValueChange = jest.fn();
  render(
    <InputSlider
      aria-label="size"
      options={[
        { value: "small", label: "Small" },
        { value: "medium", label: "Medium", disabled: true },
        { value: "large", label: "Large" },
      ]}
      value="small"
      onValueChange={onValueChange}
    />
  );

  expect(screen.getByRole("slider", { name: "size" })).toHaveAttribute(
    "aria-valuetext",
    "Small"
  );
  await user.tab();
  await user.keyboard("{End}");

  expect(onValueChange).toHaveBeenCalledWith("large");
});

it("shows a continuous value between the ends of its range", () => {
  render(
    <InputSlider
      aria-label="amount"
      value={4.25}
      min={0}
      max={10}
      step={0.01}
      onValueChange={jest.fn()}
    />
  );

  expect(screen.getByText("0.00")).toBeInTheDocument();
  expect(screen.getByText("4.25")).toBeInTheDocument();
  expect(screen.getByText("10.00")).toBeInTheDocument();
});
