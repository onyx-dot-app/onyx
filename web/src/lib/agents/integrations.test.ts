import {
  argumentOverrideError,
  draftFromLink,
  effectiveSetting,
  hasArgumentOverrideErrors,
  restoreIntegrationDrafts,
  toIntegrationInput,
  type AgentIntegrationDraft,
} from "@/lib/agents/integrations";
import type {
  AgentCatalogIntegration,
  IntegrationActionView,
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

const action: IntegrationActionView = {
  id: 5,
  key: "create_issue",
  available: true,
  display_name: "Create issue",
  description: null,
  read_only: false,
  default_policy: "ask",
  admin_policy: null,
  effective_admin_policy: "ask",
  always_asks: false,
  argument_names: [],
  mcp_server_id: null,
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
        actions: { 1: "inherit", 2: "allow" },
      },
    })
  ).toEqual(
    draft({ default: "blocked", actions: { 1: "inherit", 2: "allow" } })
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
      actions: { 3: "inherit" as const },
    },
  };
  expect(toIntegrationInput(draftFromLink(migrated), undefined)).toEqual({
    integration_id: 1,
    action_settings: { default: "blocked", actions: { 3: "inherit" } },
  });
});

test("leaves an inherit default out of the request", () => {
  expect(toIntegrationInput(draft(), undefined)).toEqual({
    integration_id: 1,
    action_settings: {},
  });
  expect(
    toIntegrationInput(draft({ actions: { 1: "blocked" } }), undefined)
  ).toEqual({
    integration_id: 1,
    action_settings: { actions: { 1: "blocked" } },
  });
  expect(
    toIntegrationInput(
      draft({ default: "ask", actions: { 1: "allow" } }),
      undefined
    )
  ).toEqual({
    integration_id: 1,
    action_settings: { default: "ask", actions: { 1: "allow" } },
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
      draft({ default: "blocked", actions: { 5: "allow" } })
    )
  ).toEqual({ policy: "allow", source: "agent" });
  expect(
    effectiveSetting(
      finalIntegration,
      action,
      draft({ actions: { 5: "allow" } })
    )
  ).toEqual({ policy: "ask", source: "integration" });
  expect(
    effectiveSetting(
      integration,
      blockedByAdmin,
      draft({ actions: { 5: "ask" } })
    )
  ).toEqual({ policy: "blocked", source: "integration" });
});

test("a restored form draft drops settings that name an action by key", () => {
  const saved = {
    ...draft(),
    actions: { 5: "allow" as const, create_issue: "blocked" as const },
    argument_overrides: [
      { action: 5, argument: "title", value: "x" },
      { action: "create_issue", argument: "body", value: "y" },
    ],
  };
  expect(
    restoreIntegrationDrafts([saved as unknown as AgentIntegrationDraft])
  ).toEqual([
    draft({
      actions: { 5: "allow" },
      argument_overrides: [{ action: 5, argument: "title", value: "x" }],
    }),
  ]);
});

// ── Argument overrides ───────────────────────────────────────────────────────

test("argument overrides round-trip through the draft", () => {
  const link = {
    integration_id: 1,
    integration_name: "Linear",
    action_settings: {
      argument_overrides: {
        7: { visitorId: "{{header.X-Visitor-Id}}", limit: "5" },
        8: { toString: "x" },
      },
    },
  };
  const loaded = draftFromLink(link);
  expect(loaded.argument_overrides).toEqual([
    {
      action: 7,
      argument: "visitorId",
      value: "{{header.X-Visitor-Id}}",
    },
    { action: 7, argument: "limit", value: "5" },
    { action: 8, argument: "toString", value: "x" },
  ]);
  expect(toIntegrationInput(loaded, undefined)).toEqual({
    integration_id: 1,
    action_settings: link.action_settings,
  });
});

test("leaves empty argument overrides out of the request", () => {
  expect(
    toIntegrationInput(
      draft({
        argument_overrides: [{ action: 1, argument: "", value: "x" }],
      }),
      undefined
    )
  ).toEqual({ integration_id: 1, action_settings: {} });
});

test("accepts only header placeholders in a value", () => {
  const row = { action: 1, argument: "visitorId", value: "" };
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

test("a save drops the settings of an action that an admin refresh deleted", () => {
  const stale = draft({
    actions: { [action.id]: "allow", 99: "blocked" },
    argument_overrides: [
      { action: action.id, argument: "team", value: "eng" },
      { action: 99, argument: "team", value: "ops" },
    ],
  });

  expect(toIntegrationInput(stale, integration)).toEqual({
    integration_id: 1,
    action_settings: {
      actions: { [action.id]: "allow" },
      argument_overrides: { [action.id]: { team: "eng" } },
    },
  });
  // Without the catalog, the draft goes as it is.
  expect(toIntegrationInput(stale, undefined).action_settings.actions).toEqual({
    [action.id]: "allow",
    99: "blocked",
  });
});
