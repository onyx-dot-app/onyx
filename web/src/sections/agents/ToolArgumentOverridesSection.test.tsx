import { useState } from "react";
import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import ToolArgumentOverridesSection from "@/sections/agents/ToolArgumentOverridesSection";
import type { AgentIntegrationDraft } from "@/lib/agents/integrations";
import type { AgentCatalogIntegration } from "@/lib/integrations/types";
import messages from "@/i18n/messages/en.json";
import { makeAction, mockFetch } from "@tests/setup/integrationTestUtils";

Element.prototype.scrollIntoView = jest.fn();

const copy = messages.agents.editor.argumentOverrides;
const CATALOG = "/api/integrations/agent-catalog";

const visitors: AgentCatalogIntegration = {
  id: 7,
  name: "Visitors",
  description: null,
  kind: "mcp",
  shape: "mcp_server",
  users_can_save_always_allow: true,
  actions: [
    makeAction({
      key: "get_visitor",
      display_name: "Get visitor",
      argument_names: ["fields", "visitorId"],
    }),
  ],
};

function draft(
  overrides: Partial<AgentIntegrationDraft> = {}
): AgentIntegrationDraft {
  return {
    integration_id: 7,
    integration_name: "Visitors",
    default: "inherit",
    actions: {},
    argument_overrides: [],
    ...overrides,
  };
}

interface HarnessProps {
  initial: AgentIntegrationDraft[];
  onChange: (value: AgentIntegrationDraft[]) => void;
}

function Harness({ initial, onChange }: HarnessProps) {
  const [value, setValue] = useState(initial);
  return (
    <ToolArgumentOverridesSection
      value={value}
      onChange={(next) => {
        setValue(next);
        onChange(next);
      }}
    />
  );
}

function setup(
  initial: AgentIntegrationDraft[],
  catalog: AgentCatalogIntegration[] = [visitors]
) {
  mockFetch({ [CATALOG]: catalog });
  const onChange = jest.fn();
  render(<Harness initial={initial} onChange={onChange} />);
  return onChange;
}

function user() {
  return setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
}

afterEach(() => {
  jest.restoreAllMocks();
});

test("adds an override, picks its argument and sets its value", async () => {
  const onChange = setup([draft()]);
  const u = user();
  // The button renders anew once the catalog loads.
  await waitFor(() =>
    expect(screen.getByRole("button", { name: copy.add.label })).toBeEnabled()
  );
  await u.click(screen.getByRole("button", { name: copy.add.label }));
  expect(onChange).toHaveBeenLastCalledWith([
    draft({
      argument_overrides: [{ action: 1, argument: "", value: "" }],
    }),
  ]);
  expect(
    screen.getByRole("combobox", { name: copy.tool.placeholder })
  ).toHaveValue("Visitors · Get visitor");
  expect(screen.getByText(copy.error.argumentRequired)).toBeInTheDocument();
  expect(
    screen.getByRole("combobox", { name: copy.argument.placeholder })
  ).toHaveAccessibleDescription(copy.error.argumentRequired);

  await u.click(
    screen.getByRole("combobox", { name: copy.argument.placeholder })
  );
  const listbox = await screen.findByRole("listbox");
  expect(
    within(listbox)
      .getAllByRole("option")
      .map((option) => option.textContent)
  ).toEqual(["fields", "visitorId"]);
  await u.click(within(listbox).getByRole("option", { name: "visitorId" }));

  await u.type(
    screen.getByRole("textbox", { name: copy.value.ariaLabel }),
    "{{{{header.X-Visitor-Id}}"
  );
  expect(onChange).toHaveBeenLastCalledWith([
    draft({
      argument_overrides: [
        {
          action: 1,
          argument: "visitorId",
          value: "{{header.X-Visitor-Id}}",
        },
      ],
    }),
  ]);
  expect(
    screen.queryByText(copy.error.argumentRequired)
  ).not.toBeInTheDocument();
});

test("shows an error for a placeholder that is not a header", async () => {
  setup([
    draft({
      argument_overrides: [
        {
          action: 1,
          argument: "visitorId",
          value: "{{user.email}}",
        },
      ],
    }),
  ]);
  expect(
    await screen.findByText("Only {{header.Name}} placeholders are allowed.")
  ).toBeInTheDocument();
});

test("does not offer an argument that another row sets", async () => {
  setup([
    draft({
      argument_overrides: [
        { action: 1, argument: "visitorId", value: "1" },
        { action: 1, argument: "", value: "" },
      ],
    }),
  ]);
  const u = user();
  const selects = await screen.findAllByRole("combobox", {
    name: copy.argument.placeholder,
  });
  await u.click(selects[1]!);
  const listbox = await screen.findByRole("listbox");
  expect(
    within(listbox)
      .getAllByRole("option")
      .map((option) => option.textContent)
  ).toEqual(["fields"]);
});

test("removes an override", async () => {
  const onChange = setup([
    draft({
      argument_overrides: [{ action: 1, argument: "visitorId", value: "1" }],
    }),
  ]);
  await user().click(
    await screen.findByRole("button", { name: copy.remove.ariaLabel })
  );
  expect(onChange).toHaveBeenLastCalledWith([draft()]);
});

test("warns about an action that the integration no longer has", async () => {
  setup([
    draft({
      argument_overrides: [{ action: 99, argument: "visitorId", value: "1" }],
    }),
  ]);
  expect(
    await screen.findByText(copy.warning.actionUnavailable)
  ).toBeInTheDocument();
});

test("does not offer an unavailable action and warns on its row", async () => {
  const hidden = {
    ...visitors,
    actions: [{ ...visitors.actions[0]!, available: false }],
  };
  setup(
    [
      draft({
        argument_overrides: [{ action: 1, argument: "visitorId", value: "1" }],
      }),
    ],
    [hidden]
  );
  expect(
    await screen.findByText(copy.warning.actionUnavailable)
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: copy.add.label })).toBeDisabled();
});

test("cannot add an override when no action is on the agent", async () => {
  setup([]);
  expect(
    await screen.findByRole("button", { name: copy.add.label })
  ).toBeDisabled();
});

// Actions with no arguments

const pinger: AgentCatalogIntegration = {
  ...visitors,
  actions: [
    makeAction({
      id: 2,
      key: "ping",
      display_name: "Ping",
      argument_names: [],
    }),
  ],
};

test("cannot add an override when no action takes arguments", async () => {
  setup([draft()], [pinger]);
  expect(
    await screen.findByRole("button", { name: copy.add.label })
  ).toBeDisabled();
});

test("does not offer an action with no arguments", async () => {
  setup(
    [draft()],
    [{ ...visitors, actions: [...pinger.actions, ...visitors.actions] }]
  );
  const u = user();
  await waitFor(() =>
    expect(screen.getByRole("button", { name: copy.add.label })).toBeEnabled()
  );
  await u.click(screen.getByRole("button", { name: copy.add.label }));
  expect(
    screen.getByRole("combobox", { name: copy.tool.placeholder })
  ).toHaveValue("Visitors · Get visitor");

  await u.click(screen.getByRole("combobox", { name: copy.tool.placeholder }));
  const listbox = await screen.findByRole("listbox");
  expect(
    within(listbox)
      .getAllByRole("option")
      .map((option) => option.textContent)
  ).toEqual(["Visitors · Get visitor"]);
});

test("keeps the current action of a row when it has no arguments", async () => {
  setup(
    [
      draft({
        argument_overrides: [{ action: 2, argument: "", value: "" }],
      }),
    ],
    [{ ...visitors, actions: [...pinger.actions, ...visitors.actions] }]
  );
  await waitFor(() =>
    expect(
      screen.getByRole("combobox", { name: copy.tool.placeholder })
    ).toHaveValue("Visitors · Ping")
  );
});

// Loading

test("shows a loader, not the add button, while the catalog loads", async () => {
  mockFetch({ [CATALOG]: () => new Promise<never>(() => {}) });
  render(<Harness initial={[draft()]} onChange={jest.fn()} />);
  expect(await screen.findByRole("status")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: copy.add.label })
  ).not.toBeInTheDocument();
});
