import { render, screen, setupUser } from "@tests/setup/test-utils";
import { Button } from "@opal/components";
import { SvgPlus } from "@opal/icons";
import { SidebarLayouts } from "@opal/layouts";

jest.mock("@opal/components", () => {
  const actual =
    jest.requireActual<typeof import("@opal/components")>("@opal/components");
  return { ...actual, Button: jest.fn(actual.Button) };
});

test("a section action is an xs icon button named by its label", async () => {
  const onClick = jest.fn();
  render(
    <SidebarLayouts.Section
      title="Projects"
      action={{ icon: SvgPlus, "aria-label": "New Project", onClick }}
    />
  );

  expect(jest.mocked(Button).mock.lastCall?.[0]).toMatchObject({
    size: "xs",
    icon: SvgPlus,
  });
  await setupUser().click(screen.getByRole("button", { name: "New Project" }));
  expect(onClick).toHaveBeenCalledTimes(1);
});
