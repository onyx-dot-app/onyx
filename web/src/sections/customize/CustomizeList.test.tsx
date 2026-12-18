import { render, screen } from "@tests/setup/test-utils";
import { InstallControl } from "@/sections/customize/CustomizeList";
import type { Placement } from "@/lib/customize/placement";

const base: Placement = {
  section: "yours",
  active: true,
  needsYou: false,
  source: { kind: "organization" },
  notes: [],
  primary: null,
  removable: true,
};
const menu = [
  {
    kind: "action" as const,
    id: "remove",
    title: "Remove",
    onSelect: jest.fn(),
  },
];
const more = "More actions for Salesforce";

test("in Your …, Reconnect takes the place of the menu", () => {
  render(
    <InstallControl
      id="1"
      name="Salesforce"
      verb="connect"
      placement={{ ...base, active: false, primary: "reconnect" }}
      onPrimary={jest.fn()}
      menu={menu}
    />
  );
  expect(screen.getByRole("button", { name: "Reconnect" })).toBeVisible();
  expect(screen.queryByRole("button", { name: more })).not.toBeInTheDocument();
});

test("in Your …, a row with no action that needs the user shows its menu", () => {
  render(
    <InstallControl
      id="1"
      name="Salesforce"
      verb="connect"
      placement={base}
      menu={menu}
    />
  );
  expect(screen.getByRole("button", { name: more })).toBeInTheDocument();
});

test("in From your organization, the + shows on hover beside the menu", () => {
  render(
    <InstallControl
      id="1"
      name="Salesforce"
      verb="connect"
      placement={{ ...base, section: "organization", primary: "connect" }}
      onPrimary={jest.fn()}
      menu={menu}
    />
  );
  expect(
    screen
      .getByRole("button", { name: "Connect Salesforce" })
      .closest(".hoverable-item")
  ).not.toBeNull();
  expect(screen.getByRole("button", { name: more })).toBeInTheDocument();
});

test("a local example cannot be connected or reconnected", () => {
  render(
    <InstallControl
      id="9860000303"
      name="Salesforce"
      verb="connect"
      placement={{ ...base, active: false, primary: "reconnect" }}
      onPrimary={jest.fn()}
      menu={menu}
    />
  );
  expect(screen.getByRole("button", { name: "Reconnect" })).toBeDisabled();
});
