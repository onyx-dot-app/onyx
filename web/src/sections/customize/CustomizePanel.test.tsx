import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { BackLink } from "@/sections/customize/CustomizeDetailLayout";
import CustomizePanel, {
  CreatePage,
} from "@/sections/customize/CustomizePanel";

const mockReplace = jest.fn();
jest.mock("next/navigation", () => {
  const { nextNavigationMock } = jest.requireActual<
    typeof import("@tests/setup/mocks/nextNavigation")
  >("@tests/setup/mocks/nextNavigation");
  return {
    ...nextNavigationMock,
    useRouter: () => ({
      ...nextNavigationMock.useRouter(),
      replace: mockReplace,
    }),
  };
});

beforeEach(() => mockReplace.mockClear());

function renderPanel(canLeave: () => boolean, onPlugin = jest.fn()) {
  render(
    <CustomizePanel
      trail={[
        { label: "Skills", href: "/app/customize/skills" },
        { label: "42crunch API testing", onClick: onPlugin },
      ]}
      title="code-to-oas"
      description="Turns code into an OpenAPI spec."
      canLeave={canLeave}
      loading={false}
      error={false}
    />
  );
  return onPlugin;
}

test("the title row is the trail: links to the pages above, then the page", () => {
  window.history.replaceState(null, "", "/app/customize/skills/code-to-oas");
  renderPanel(() => true);

  const title = screen.getByLabelText("admin-page-title");
  expect(within(title).getByRole("link", { name: "Skills" })).toHaveAttribute(
    "href",
    "/app/customize/skills"
  );
  expect(
    within(title).getByRole("button", { name: "42crunch API testing" })
  ).toBeInTheDocument();
  expect(
    within(title).getByRole("heading", { level: 1, name: "code-to-oas" })
  ).toBeInTheDocument();
});

test("every trail part is set like a page title and breaks a long name", () => {
  const { unmount } = render(
    <CustomizePanel title="Skills" loading={false} error={false} />
  );
  const titleFont =
    [
      ...screen.getByRole("heading", { level: 1, name: "Skills" }).classList,
    ].find((name) => name.startsWith("font-")) ?? "";
  expect(titleFont).toMatch(/^font-/);
  unmount();

  renderPanel(() => true);
  const parts = [
    within(screen.getByRole("link", { name: "Skills" })).getByText("Skills"),
    within(
      screen.getByRole("button", { name: "42crunch API testing" })
    ).getByText("42crunch API testing"),
    screen.getByRole("heading", { level: 1, name: "code-to-oas" }),
  ];
  for (const part of parts) {
    expect(part).toHaveClass(titleFont, "wrap-anywhere");
  }
});

test("a trail button asks canLeave first", async () => {
  window.history.replaceState(null, "", "/app/customize/skills/code-to-oas");
  let leave = false;
  const onPlugin = renderPanel(() => leave);
  const user = setupUser();

  await user.click(
    screen.getByRole("button", { name: "42crunch API testing" })
  );
  expect(onPlugin).not.toHaveBeenCalled();

  leave = true;
  await user.click(
    screen.getByRole("button", { name: "42crunch API testing" })
  );
  expect(onPlugin).toHaveBeenCalledTimes(1);
});

test("a trail link opens its page once, at the same scroll, after canLeave", async () => {
  window.history.replaceState(null, "", "/app/customize/skills/code-to-oas");
  let leave = false;
  renderPanel(() => leave);
  const user = setupUser();
  const skills = screen.getByRole("link", { name: "Skills" });

  await user.click(skills);
  expect(window.location.pathname).toBe("/app/customize/skills/code-to-oas");
  expect(mockReplace).not.toHaveBeenCalled();

  leave = true;
  await user.click(skills);
  expect(window.location.pathname).toBe("/app/customize/skills");
  expect(mockReplace).toHaveBeenCalledTimes(1);
  expect(mockReplace).toHaveBeenCalledWith("/app/customize/skills", {
    scroll: false,
  });
});

test("a back link in place of a trail sits above the title and asks canLeave first", async () => {
  const page = "/app/customize/plugins?marketplaces=new";
  window.history.replaceState(null, "", page);
  let leave = false;
  render(
    <CustomizePanel
      back={<BackLink to="/app/customize/plugins" label="Plugins" />}
      title="Add Marketplace"
      canLeave={() => leave}
      loading={false}
      error={false}
    />
  );
  const user = setupUser();
  const back = screen.getByRole("link", { name: "Plugins" });
  const title = screen.getByLabelText("admin-page-title");
  expect(title).not.toContainElement(back);
  expect(back.compareDocumentPosition(title)).toBe(
    Node.DOCUMENT_POSITION_FOLLOWING
  );

  await user.click(back);
  expect(window.location.pathname + window.location.search).toBe(page);

  leave = true;
  await user.click(back);
  expect(window.location.pathname + window.location.search).toBe(
    "/app/customize/plugins"
  );
});

test("a create page shows its back link in place of a trail", () => {
  render(
    <CreatePage
      back={<BackLink to="/app/customize/plugins" label="Plugins" />}
      parts={{
        title: "Upload Plugin",
        body: <p>Fields</p>,
        footer: <p>Buttons</p>,
      }}
    />
  );

  expect(screen.getByRole("link", { name: "Plugins" })).toHaveAttribute(
    "href",
    "/app/customize/plugins"
  );
  const title = screen.getByLabelText("admin-page-title");
  expect(within(title).queryByRole("link")).not.toBeInTheDocument();
  expect(
    within(title).getByRole("heading", { level: 1, name: "Upload Plugin" })
  ).toBeInTheDocument();
});
