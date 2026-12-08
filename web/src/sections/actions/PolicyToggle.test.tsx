import { render, screen } from "@tests/setup/test-utils";
import PolicyToggle from "@/sections/actions/PolicyToggle";

test("the chosen policy is pressed and drawn as selected; the others are not", () => {
  render(<PolicyToggle value="ask" label="Search" onChange={jest.fn()} />);

  const ask = screen.getByRole("button", { name: "Ask" });
  expect(ask).toHaveAttribute("aria-pressed", "true");
  expect(ask).toHaveAttribute("data-interactive-state", "selected");

  for (const name of ["Allow", "Blocked"]) {
    const other = screen.getByRole("button", { name });
    expect(other).toHaveAttribute("aria-pressed", "false");
    expect(other).toHaveAttribute("data-interactive-state", "empty");
  }
});

test("no value selects no button", () => {
  render(<PolicyToggle value={null} label="Search" onChange={jest.fn()} />);

  for (const button of screen.getAllByRole("button")) {
    expect(button).toHaveAttribute("aria-pressed", "false");
    expect(button).toHaveAttribute("data-interactive-state", "empty");
  }
});
