import { render, screen } from "@tests/setup/test-utils";
import { RowControl } from "@/sections/customize/PlacementRow";
import MoreMenu from "@/sections/customize/MoreMenu";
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
const more = "More actions for Salesforce";
const menu = (
  <MoreMenu
    label={more}
    items={[
      {
        kind: "action" as const,
        id: "disable",
        title: "Disable",
        onSelect: jest.fn(),
      },
    ]}
  />
);

test("in Your …, Reconnect takes the place of the menu", () => {
  render(
    <RowControl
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
    <RowControl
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
    <RowControl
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
    <RowControl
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
