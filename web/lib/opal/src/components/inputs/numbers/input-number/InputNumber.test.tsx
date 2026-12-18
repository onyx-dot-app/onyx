import { useState } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import InputNumber from "@opal/components/inputs/numbers/input-number/components";

interface HarnessProps {
  min?: number;
  initial?: number | null;
  allowEmpty?: boolean;
  nullOnClear?: boolean;
}

function Harness({
  min,
  initial = null,
  allowEmpty,
  nullOnClear,
}: HarnessProps) {
  const [value, setValue] = useState<number | null>(initial);
  return (
    <>
      <InputNumber
        id="n"
        value={value}
        onChange={setValue}
        min={min}
        allowEmpty={allowEmpty}
        nullOnClear={nullOnClear}
      />
      <output data-testid="value">{String(value)}</output>
    </>
  );
}

it("takes a typed negative value when min is negative", async () => {
  const user = userEvent.setup();
  render(<Harness min={-1} />);

  await user.type(screen.getByRole("textbox"), "-1");

  expect(screen.getByRole("textbox")).toHaveValue("-1");
  expect(screen.getByTestId("value")).toHaveTextContent("-1");
});

it("ignores a minus sign when min is not negative", async () => {
  const user = userEvent.setup();
  render(<Harness min={0} />);

  await user.type(screen.getByRole("textbox"), "-5");

  expect(screen.getByRole("textbox")).toHaveValue("5");
  expect(screen.getByTestId("value")).toHaveTextContent("5");
});

it("commits null when a cleared field loses focus", async () => {
  const user = userEvent.setup();
  render(<Harness initial={5} />);

  await user.clear(screen.getByRole("textbox"));
  await user.tab();

  expect(screen.getByTestId("value")).toHaveTextContent("null");
});

it("keeps the value while a cleared field has focus, unless nullOnClear is set", async () => {
  const user = userEvent.setup();
  const { unmount } = render(<Harness initial={5} />);
  await user.clear(screen.getByRole("textbox"));
  expect(screen.getByTestId("value")).toHaveTextContent("5");
  unmount();

  render(<Harness initial={5} nullOnClear />);
  await user.clear(screen.getByRole("textbox"));
  expect(screen.getByTestId("value")).toHaveTextContent("null");
});

it("restores the value of a cleared field that does not allow empty", async () => {
  const user = userEvent.setup();
  render(<Harness initial={5} allowEmpty={false} />);

  await user.clear(screen.getByRole("textbox"));
  await user.tab();

  expect(screen.getByRole("textbox")).toHaveValue("5");
  expect(screen.getByTestId("value")).toHaveTextContent("5");
});

it("shows the value suffix only beside a value", async () => {
  const user = userEvent.setup();
  render(
    <InputNumber
      id="n"
      value={null}
      onChange={() => {}}
      placeholder="No token limit"
      valueSuffix="K"
      plain
    />
  );
  expect(screen.queryByText("K")).toBeNull();
  await user.type(screen.getByPlaceholderText("No token limit"), "100");
  expect(screen.getByText("K")).toBeInTheDocument();
});
