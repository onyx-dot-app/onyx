import {
  argumentOverrideError,
  draftFromLink,
  effectiveSetting,
  hasArgumentOverrideErrors,
  toIntegrationInput,
  type AgentIntegrationDraft,
} from "@/lib/agents/integrations";
import type {
  AgentCatalogIntegration,
  IntegrationAction,
} from "@/lib/integrations/types";

function draft(
  overrides: Partial<AgentIntegrationDraft> = {}
): AgentIntegrationDraft {
  return {
    integration_id: 1,
    integration_name: "Linear",
    default: "inherit",
    actions: {},
    argument_overrides: [],
    ...overrides,
  };
}

const action: IntegrationAction = {
  key: "create_issue",
  display_name: "Create issue",
  description: null,
  read_only: false,
  default_policy: "ask",
  admin_policy: null,
  effective_admin_policy: "ask",
  always_asks: false,
  argument_names: [],
};

const integration: AgentCatalogIntegration = {
  id: 1,
  name: "Linear",
  description: null,
  kind: "mcp",
  shape: "mcp_server",
  users_can_save_always_allow: true,
  actions: [action],
};

test("loads stored settings and keeps inherit entries", () => {
  expect(
    draftFromLink({
      integration_id: 1,
      integration_name: "Linear",
      action_settings: {
        default: "blocked",
        actions: { a: "inherit", b: "allow" },
      },
    })
  ).toEqual(
    draft({ default: "blocked", actions: { a: "inherit", b: "allow" } })
  );
  expect(
    draftFromLink({
      integration_id: 1,
      integration_name: "Linear",
      action_settings: {},
    })
  ).toEqual(draft());
});

test("a migrated link saves back unchanged", () => {
  const migrated = {
    integration_id: 1,
    integration_name: "Linear",
    action_settings: {
      default: "blocked" as const,
      actions: { hello: "inherit" as const },
    },
  };
  expect(toIntegrationInput(draftFromLink(migrated))).toEqual({
    integration_id: 1,
    action_settings: { default: "blocked", actions: { hello: "inherit" } },
  });
});

test("leaves an inherit default out of the request", () => {
  expect(toIntegrationInput(draft())).toEqual({
    integration_id: 1,
    action_settings: {},
  });
  expect(toIntegrationInput(draft({ actions: { a: "blocked" } }))).toEqual({
    integration_id: 1,
    action_settings: { actions: { a: "blocked" } },
  });
  expect(
    toIntegrationInput(draft({ default: "ask", actions: { a: "allow" } }))
  ).toEqual({
    integration_id: 1,
    action_settings: { default: "ask", actions: { a: "allow" } },
  });
});

test("follows the backend order for the setting that applies", () => {
  const blockedByAdmin = {
    ...action,
    effective_admin_policy: "blocked" as const,
  };
  const finalIntegration = {
    ...integration,
    users_can_save_always_allow: false,
  };
  expect(effectiveSetting(integration, action, draft())).toEqual({
    policy: "ask",
    source: "integration",
  });
  expect(
    effectiveSetting(integration, action, draft({ default: "blocked" }))
  ).toEqual({ policy: "blocked", source: "agentDefault" });
  expect(
    effectiveSetting(
      integration,
      action,
      draft({ default: "blocked", actions: { create_issue: "allow" } })
    )
  ).toEqual({ policy: "allow", source: "agent" });
  expect(
    effectiveSetting(
      finalIntegration,
      action,
      draft({ actions: { create_issue: "allow" } })
    )
  ).toEqual({ policy: "ask", source: "integration" });
  expect(
    effectiveSetting(
      integration,
      blockedByAdmin,
      draft({ actions: { create_issue: "ask" } })
    )
  ).toEqual({ policy: "blocked", source: "integration" });
});

test("an action named like an Object member uses the default", () => {
  const named = { ...action, key: "constructor" };
  expect(effectiveSetting(integration, named, draft())).toEqual({
    policy: "ask",
    source: "integration",
  });
});

// ── Argument overrides ───────────────────────────────────────────────────────

test("argument overrides round-trip through the draft", () => {
  const link = {
    integration_id: 1,
    integration_name: "Linear",
    action_settings: {
      argument_overrides: {
        get_visitor: { visitorId: "{{header.X-Visitor-Id}}", limit: "5" },
        constructor: { toString: "x" },
      },
    },
  };
  const loaded = draftFromLink(link);
  expect(loaded.argument_overrides).toEqual([
    {
      action: "get_visitor",
      argument: "visitorId",
      value: "{{header.X-Visitor-Id}}",
    },
    { action: "get_visitor", argument: "limit", value: "5" },
    { action: "constructor", argument: "toString", value: "x" },
  ]);
  expect(toIntegrationInput(loaded)).toEqual({
    integration_id: 1,
    action_settings: link.action_settings,
  });
});

test("leaves empty argument overrides out of the request", () => {
  expect(
    toIntegrationInput(
      draft({
        argument_overrides: [{ action: "a", argument: "", value: "x" }],
      })
    )
  ).toEqual({ integration_id: 1, action_settings: {} });
});

test("accepts only header placeholders in a value", () => {
  const row = { action: "a", argument: "visitorId", value: "" };
  expect(argumentOverrideError(row)).toBeNull();
  expect(
    argumentOverrideError({ ...row, value: "id-{{ header.X-Visitor-Id }}" })
  ).toBeNull();
  expect(argumentOverrideError({ ...row, value: "{{user.email}}" })).toBe(
    "invalidPlaceholder"
  );
  expect(argumentOverrideError({ ...row, value: "{{header.}}" })).toBe(
    "invalidPlaceholder"
  );
  expect(argumentOverrideError({ ...row, argument: " " })).toBe(
    "argumentRequired"
  );
  expect(
    hasArgumentOverrideErrors([
      draft({ argument_overrides: [{ ...row, value: "{{x}}" }] }),
    ])
  ).toBe(true);
  expect(
    hasArgumentOverrideErrors([draft({ argument_overrides: [row] })])
  ).toBe(false);
});
