import {
  agentFormValues,
  createRequest,
  invalidOverrides,
  agentPatch,
  changedTabs,
} from "@/sections/agents/editor/agentForm";

// The catalog lists no tool, so no switch shows: search is unavailable now,
// and the code tool never has a switch. The agent keeps both.
const stored = {
  ...agentFormValues(undefined, {}),
  enable_knowledge: true,
  kept_tools: [
    { id: 1, in_code_tool_id: "SearchTool" },
    { id: 9, in_code_tool_id: "PythonTool" },
  ],
};

test("Knowledge off removes an unavailable search tool and keeps the others", () => {
  const patch = agentPatch(
    { ...stored, enable_knowledge: false },
    stored,
    {},
    true
  );

  expect(patch.remove_tool_ids).toEqual([1]);
  expect(patch.add_tool_ids).toBeUndefined();
});

test("a save that keeps Knowledge on sends no tools", () => {
  const patch = agentPatch(
    { ...stored, document_set_ids: [3] },
    stored,
    {},
    true
  );

  expect(patch).toEqual({ document_set_ids: [3] });
});

test("a restored draft of the old editor creates the agent with all its fields", () => {
  const draft = {
    ...agentFormValues(undefined, {}),
    name: "Drafted agent",
    reminders: "Answer in English.",
    starter_messages: ["How do I reset my password?", "", "", ""],
  };

  expect(createRequest(draft, {}, true)).toMatchObject({
    name: "Drafted agent",
    task_prompt: "Answer in English.",
    starter_messages: [
      {
        message: "How do I reset my password?",
        name: "How do I reset my password?",
      },
    ],
  });
});

test("a change on two tabs marks both, and an override change marks Settings", () => {
  const integration = {
    integration_id: 5,
    integration_name: "Linear",
    default: "ask" as const,
    actions: {},
    argument_overrides: [],
  };
  const initial = { ...stored, integrations: [integration] };

  expect(
    changedTabs(
      { ...initial, description: "New", instructions: "New" },
      initial
    )
  ).toEqual(new Set(["overview", "instructions"]));
  expect(
    changedTabs(
      {
        ...initial,
        integrations: [
          {
            ...integration,
            argument_overrides: [{ action: 1, argument: "team", value: "A" }],
          },
        ],
      },
      initial
    )
  ).toEqual(new Set(["settings"]));
});

test("a link change sends only that link, and a removed link its id", () => {
  const link = (integration_id: number, value: "ask" | "allow") => ({
    integration_id,
    integration_name: `Integration ${integration_id}`,
    default: value,
    actions: {},
    argument_overrides: [],
  });
  const initial = {
    ...stored,
    integrations: [link(5, "ask"), link(6, "ask"), link(7, "ask")],
  };

  const patch = agentPatch(
    { ...initial, integrations: [link(5, "allow"), link(6, "ask")] },
    initial,
    {},
    true
  );

  expect(patch.set_integrations?.map((item) => item.integration_id)).toEqual([
    5,
  ]);
  expect(patch.remove_integration_ids).toEqual([7]);
  expect(patch.add_tool_ids).toBeUndefined();
});

test("an empty description turns delegation off, whatever the switch holds", () => {
  const on = {
    ...stored,
    description: "Answers billing",
    allow_delegation: true,
  };
  expect(
    agentPatch({ ...on, description: "" }, on, {}, true).allow_delegation
  ).toBe(false);
  const off = {
    ...stored,
    description: "Answers billing",
    allow_delegation: false,
  };
  expect(
    agentPatch(
      { ...off, description: "", allow_delegation: true },
      off,
      {},
      true
    )
  ).not.toHaveProperty("allow_delegation");
});

test("create leaves out a restored override that is not valid", () => {
  const draft = {
    ...agentFormValues(undefined, {}),
    name: "Drafted agent",
    integrations: [
      {
        integration_id: 5,
        integration_name: "Linear",
        default: "ask" as const,
        actions: {},
        argument_overrides: [
          { action: 1, argument: "team", value: "A" },
          { action: 1, argument: "", value: "B" },
          { action: 2, argument: "team", value: "{{foo}}" },
        ],
      },
    ],
  };

  const request = createRequest(draft, {}, true);

  expect(
    JSON.stringify(request.integrations[0]?.action_settings.argument_overrides)
  ).toBe(JSON.stringify({ 1: { team: "A" } }));
  expect(invalidOverrides(draft)).toEqual([
    "Linear:  = B",
    "Linear: team = {{foo}}",
  ]);
});

test("create carries the sharing and avatar of a restored draft", () => {
  const draft = {
    ...agentFormValues(undefined, {}),
    name: "Drafted agent",
    icon_name: "Info",
    is_public: true,
    shared_user_ids: ["user-1"],
    shared_group_ids: [4],
  };

  expect(createRequest(draft, {}, true)).toMatchObject({
    icon_name: "Info",
    is_public: true,
    users: ["user-1"],
    groups: [4],
  });
});

test("a save of an agent with documents and no search tool turns search on", () => {
  const tools = { search: { id: 1, in_code_tool_id: "SearchTool" } };
  const initial = agentFormValues(
    {
      attached_documents: [{ id: "doc-1" }],
      tools: [],
    } as unknown as Parameters<typeof agentFormValues>[0],
    tools as unknown as Parameters<typeof agentFormValues>[1]
  );
  expect(initial.enable_knowledge).toBe(true);

  const patch = agentPatch(
    { ...initial, instructions: "Answer briefly." },
    initial,
    tools as unknown as Parameters<typeof agentPatch>[2],
    true
  );

  expect(patch.add_tool_ids).toEqual([1]);
});

test("create turns delegation off for a restored draft with no description", () => {
  const draft = {
    ...agentFormValues(undefined, {}),
    name: "Drafted agent",
    description: "  ",
    allow_delegation: true,
  };

  expect(createRequest(draft, {}, true).allow_delegation).toBe(false);
});
