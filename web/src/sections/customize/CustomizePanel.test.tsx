import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import CustomizePanel, {
  CreatePage,
  type DetailHeader,
} from "@/sections/customize/CustomizePanel";
import { headerActionNames, headerActions } from "@tests/setup/detailHeader";
import {
  getWindowPlaces,
  rememberWindowPlace,
} from "@/lib/sidebar/windowPlaces";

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
    usePathname: () => window.location.pathname,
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
      back={{ href: "/app/customize/plugins", title: "Plugins" }}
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
      back={{ href: "/app/customize/plugins", title: "Plugins" }}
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

function renderHeader(header: DetailHeader) {
  render(
    <CustomizePanel
      trail={[{ label: "Skills", href: "/app/customize/skills" }]}
      title="code-to-oas"
      badge={{ title: "Required" }}
      header={header}
      loading={false}
      error={false}
    />
  );
}

const FULL_HEADER: DetailHeader = {
  edit: { label: "Edit skill", onClick: jest.fn() },
  remove: { label: "Delete skill", onClick: jest.fn() },
  secondary: { label: "Share", onClick: jest.fn() },
  primary: { on: false, onClick: jest.fn() },
};

test("the trash is a button, never a link", () => {
  const remove: DetailHeader["remove"] = {
    label: "Delete skill",
    onClick: jest.fn(),
    // @ts-expect-error The trash opens a confirmation; it takes no link.
    href: "/elsewhere",
  };
  renderHeader({ remove });
  expect(
    screen.getByRole("button", { name: "Delete skill" })
  ).not.toHaveAttribute("href");
});

test("the header slots keep one order, and the More menu is last when it has items", () => {
  renderHeader({
    ...FULL_HEADER,
    overflow: {
      label: "More actions",
      items: [
        { kind: "action", id: "pause", title: "Pause", onSelect: jest.fn() },
      ],
    },
  });

  expect(headerActionNames()).toEqual([
    "Edit skill",
    "Delete skill",
    "Share",
    "Enable",
    "More actions",
  ]);
  const [edit, remove, , toggle, more] = headerActions();
  for (const icon of [edit, remove, more])
    expect(icon).toHaveAttribute("data-interactive-prominence", "tertiary");
  expect(toggle).toHaveAttribute("data-interactive-prominence", "primary");
});

test("an empty slot takes no place, and an empty More menu does not show", () => {
  renderHeader({
    remove: FULL_HEADER.remove,
    primary: { on: true, onClick: jest.fn() },
    overflow: { label: "More actions", items: [] },
  });

  expect(headerActionNames()).toEqual(["Delete skill", "Disable"]);
  const toggle = headerActions()[1];
  expect(toggle).toHaveAttribute("data-interactive-prominence", "secondary");
  expect(toggle).toHaveAttribute("data-interactive-variant", "default");
});

test("a toggle that cannot change now shows its reason in its place", () => {
  renderHeader({
    edit: FULL_HEADER.edit,
    primary: { reason: "Used by Review kit" },
  });

  expect(headerActionNames()).toEqual(["Edit skill"]);
  expect(screen.getByText("Used by Review kit")).toBeVisible();
});

test("the badge sits beside the title, not among the actions", () => {
  renderHeader(FULL_HEADER);

  expect(
    within(screen.getByLabelText("admin-page-title")).getByText("Required")
  ).toBeInTheDocument();
});

test("a list page's primary action is the primary button at the end", () => {
  renderHeader({
    primary: { label: "Add marketplace", onClick: jest.fn() },
  });

  expect(headerActionNames()).toEqual(["Add marketplace"]);
  expect(headerActions()[0]).toHaveAttribute(
    "data-interactive-prominence",
    "primary"
  );
});

test("a pending primary action shows its loader, keeps its look and ignores a second click", async () => {
  const onClick = jest.fn();
  renderHeader({ primary: { on: false, onClick, pending: true } });

  const button = screen.getByRole("button", { name: "Enable" });
  expect(within(button).getByRole("status")).toBeInTheDocument();
  expect(button).toBeEnabled();
  expect(button).not.toHaveAttribute("aria-disabled");
  expect(button).toHaveAttribute("data-interactive-prominence", "primary");
  await setupUser().click(button);
  await setupUser().click(button);
  expect(onClick).not.toHaveBeenCalled();
});

test("labeled header buttons have no icon; only the icon buttons do", () => {
  renderHeader({
    ...FULL_HEADER,
    overflow: {
      label: "More actions",
      items: [
        { kind: "action", id: "pause", title: "Pause", onSelect: jest.fn() },
      ],
    },
  });

  const [edit, remove, share, primary, more] = headerActions();
  for (const labeled of [share, primary])
    expect(labeled!.querySelector("svg")).toBeNull();
  for (const icon of [edit, remove, more])
    expect(icon!.querySelector("svg")).not.toBeNull();
});

test("the reason text is as tall as the header buttons", () => {
  renderHeader({
    edit: FULL_HEADER.edit,
    primary: { reason: "Used by Review kit" },
  });

  const row = screen.getByLabelText("admin-page-title").nextElementSibling!;
  const reason = row.lastElementChild!;
  expect(reason).toHaveTextContent("Used by Review kit");
  // The `lg` button's line height, 36px.
  expect(headerActions()[0]).toHaveClass("h-(--height-line-h1-headline)");
  expect(reason).toHaveStyle({ minHeight: "2.25rem" });
  expect(reason).toHaveClass("justify-center");
});

test("Try in chat alone in the header is a labeled button with no icon", async () => {
  const onClick = jest.fn();
  renderHeader({ tryInChat: { onClick } });

  expect(headerActionNames()).toEqual(["Try in chat"]);
  const [button] = headerActions();
  expect(button).toHaveTextContent("Try in chat");
  expect(button?.querySelector("svg")).toBeNull();
  await setupUser().click(screen.getByRole("button", { name: "Try in chat" }));
  expect(onClick).toHaveBeenCalled();
});

test("beside another button, Try in chat is the last item of More", async () => {
  const onClick = jest.fn();
  const user = setupUser();
  renderHeader({
    primary: { on: true, onClick: jest.fn() },
    tryInChat: { onClick },
  });

  expect(headerActionNames()).toEqual(["Disable", "More actions"]);
  await user.click(screen.getByRole("button", { name: "More actions" }));
  const items = screen.getAllByRole("menuitem");
  expect(items.at(-1)).toHaveTextContent("Try in chat");
  await user.click(screen.getByRole("menuitem", { name: "Try in chat" }));
  expect(onClick).toHaveBeenCalled();
});

test("a page that is gone is forgotten as its window's place, so the rail opens the tab", () => {
  window.history.replaceState(null, "", "/app/customize/skills/gone");
  rememberWindowPlace("customize", "/app/customize/skills/gone?tab=contents");
  render(
    <CustomizePanel
      trail={[{ label: "Skills", href: "/app/customize/skills" }]}
      title=""
      loading={false}
      error={false}
      notFound="This skill is not available to you, or it was removed."
    />
  );
  expect(getWindowPlaces().customize).toBeUndefined();
});

test("a page that loads keeps its window's place", () => {
  window.history.replaceState(null, "", "/app/customize/skills/here");
  rememberWindowPlace("customize", "/app/customize/skills/here");
  render(
    <CustomizePanel
      trail={[{ label: "Skills", href: "/app/customize/skills" }]}
      title="here"
      loading={false}
      error={false}
    />
  );
  expect(getWindowPlaces().customize).toBe("/app/customize/skills/here");
});
