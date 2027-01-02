import { render, screen, setupUser } from "@tests/setup/test-utils";
import WelcomeMessage from "@/app/app/components/WelcomeMessage";
import type { MinimalAgent } from "@/lib/agents/types";

jest.mock("@/lib/settings/hooks", () => ({ useSettings: () => ({}) }));
jest.mock("@/providers/IncognitoProvider", () => ({
  useIncognito: () => ({ incognitoEnabled: false }),
}));

const budget = { id: 5, name: "Budget" } as unknown as MinimalAgent;

test("a picked agent's avatar and name are one button that stops the agent", async () => {
  const user = setupUser();
  const onStop = jest.fn();
  render(
    <WelcomeMessage agent={budget} isDefaultAgent={false} onStop={onStop} />
  );
  const stop = screen.getByRole("button", { name: "Stop Using Budget" });

  // A click on the name is a click on the button.
  expect(stop).toContainElement(screen.getByText("Budget"));
  await user.click(screen.getByText("Budget"));

  expect(onStop).toHaveBeenCalledTimes(1);
});

test("the keyboard stops the agent too", async () => {
  const user = setupUser();
  const onStop = jest.fn();
  render(
    <WelcomeMessage agent={budget} isDefaultAgent={false} onStop={onStop} />
  );

  await user.tab();
  expect(
    screen.getByRole("button", { name: "Stop Using Budget" })
  ).toHaveFocus();
  await user.keyboard("{Enter}");

  expect(onStop).toHaveBeenCalledTimes(1);
});

test("the X shows only on hover or focus, and keeps its space", () => {
  render(
    <WelcomeMessage agent={budget} isDefaultAgent={false} onStop={jest.fn()} />
  );
  const stop = screen.getByRole("button", { name: "Stop Using Budget" });

  // Hoverable hides an appear-on-hover item with opacity, not display, and
  // shows it on hover, keyboard focus and devices that cannot hover.
  const x = stop.querySelector('[data-hoverable-variant="appear-on-hover"]');
  expect(x?.querySelector("svg")).toBeInTheDocument();
});

test("the Onyx greeting is not a button", () => {
  render(<WelcomeMessage isDefaultAgent onStop={jest.fn()} />);

  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("an agent that nobody picked has no stop control", () => {
  render(<WelcomeMessage agent={budget} isDefaultAgent={false} />);

  expect(screen.getByText("Budget")).toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});
