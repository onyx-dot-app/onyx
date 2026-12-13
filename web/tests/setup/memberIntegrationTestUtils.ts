import type {
  IntegrationAccess,
  MemberAction,
  MemberIntegration,
} from "@/lib/integrations/types";

export function makeAccess(
  overrides: Partial<IntegrationAccess> = {}
): IntegrationAccess {
  return {
    state: "not_connected",
    reason: "never_connected",
    message: null,
    required: false,
    installation_policy: "AVAILABLE",
    user_choice: true,
    user_enabled: true,
    can_manage: false,
    ...overrides,
  };
}

export function makeMemberIntegration(
  overrides: Partial<MemberIntegration> = {}
): MemberIntegration {
  return {
    id: 1,
    kind: "mcp",
    shape: "mcp_server",
    name: "Linear",
    description: "Manage issues",
    auth_mode: "individual",
    auth_method: "oauth2",
    credential_fields: [],
    status: {
      state: "not_connected",
      reason: null,
      uses_organization_connection: false,
    },
    access: makeAccess(),
    users_can_save_always_allow: false,
    credential_values: {},
    server_url: "https://mcp.linear.app/mcp",
    catalog_key: null,
    products: [],
    created_by_you: false,
    used_by_plugins: [],
    ...overrides,
    editable_description:
      "editable_description" in overrides
        ? (overrides.editable_description ?? null)
        : "description" in overrides
          ? (overrides.description ?? null)
          : "Manage issues",
  };
}

export function makeMemberAction(
  overrides: Partial<MemberAction> = {}
): MemberAction {
  return {
    id: 1,
    key: "create_issue",
    available: true,
    display_name: "Create issue",
    description: "Make a new issue",
    read_only: false,
    default_policy: "ask",
    admin_policy: null,
    effective_admin_policy: "ask",
    always_asks: false,
    argument_names: [],
    mcp_server_id: null,
    user_policy: null,
    ...overrides,
  };
}
