import { fireEvent, render, screen } from "@tests/setup/test-utils";
import { InputCheckbox } from "@opal/components";

test.each([" ", "Enter"])(
  "a disabled checkbox that keeps focus takes %j without toggling or scrolling",
  (key) => {
    const onCheckedChange = jest.fn();
    render(
      <InputCheckbox
        aria-label="Select row"
        disabled
        focusableWhenDisabled
        onCheckedChange={onCheckedChange}
      />
    );
    const checkbox = screen.getByRole("checkbox", { name: "Select row" });
    checkbox.focus();
    expect(checkbox).toHaveFocus();

    // fireEvent returns false when a handler prevented the default action.
    expect(fireEvent.keyDown(checkbox, { key })).toBe(false);
    expect(onCheckedChange).not.toHaveBeenCalled();
  }
);

test("Space toggles an enabled checkbox", () => {
  const onCheckedChange = jest.fn();
  render(
    <InputCheckbox aria-label="Select row" onCheckedChange={onCheckedChange} />
  );
  const checkbox = screen.getByRole("checkbox", { name: "Select row" });
  checkbox.focus();
  expect(fireEvent.keyDown(checkbox, { key: " " })).toBe(false);
  expect(onCheckedChange).toHaveBeenCalledWith(true);
});

test("the hover interaction marks the surface without the pointer", () => {
  const { rerender } = render(<InputCheckbox aria-label="Select row" />);
  const checkbox = screen.getByRole("checkbox", { name: "Select row" });
  expect(checkbox).not.toHaveAttribute("data-interaction");
  rerender(<InputCheckbox aria-label="Select row" interaction="hover" />);
  expect(checkbox).toHaveAttribute("data-interaction", "hover");
});
