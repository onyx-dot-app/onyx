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
