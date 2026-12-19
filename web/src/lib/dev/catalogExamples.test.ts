import { agents, integrations, skills } from "./catalogExamples";
import { INTEGRATION_STATE_REASONS } from "@/lib/integrations/types";

it("covers every agent access level with each sharing status that permits it", () => {
  for (const visibility of ["PUBLIC", "SHARED", "PRIVATE"]) {
    const rows = agents.filter((agent) => agent.sharing_status === visibility);
    expect(new Set(rows.map((agent) => agent.user_permission))).toEqual(
      new Set(
        visibility === "PRIVATE" ? ["OWNER"] : ["VIEWER", "EDITOR", "OWNER"]
      )
    );
    for (const agent of rows) {
      expect(agent.is_public).toBe(visibility === "PUBLIC");
      expect(agent.group_shares.length > 0).toBe(visibility === "SHARED");
    }
  }
});

it("covers member connection reasons, integration shapes and authentication options", () => {
  const memberReasons = INTEGRATION_STATE_REASONS.filter(
    (reason) =>
      ![
        "tools_not_loaded",
        "needs_own_client",
        "not_supported",
        "product_off",
      ].includes(reason)
  );
  expect(new Set(integrations.map((item) => item.access.reason))).toEqual(
    new Set([null, ...memberReasons])
  );
  expect(new Set(integrations.map((item) => item.access.state))).toEqual(
    new Set(["not_available", "not_connected", "connected"])
  );
  expect(new Set(integrations.map((item) => item.shape))).toEqual(
    new Set(["mcp_server", "openapi", "graphql"])
  );
  expect(new Set(integrations.map((item) => item.auth_mode))).toEqual(
    new Set(["none", "individual", "shared"])
  );
  expect(new Set(integrations.map((item) => item.auth_method))).toEqual(
    new Set([
      null,
      "api_key",
      "oauth2",
      "onyx_login",
      "managed",
      "client_credentials",
    ])
  );
});

it.each(["skill", "plugin"])(
  "covers %s installation and review states",
  (kind) => {
    const rows = skills.filter((item) => item.kind === kind);
    expect(new Set(rows.map((item) => item.installation_policy))).toEqual(
      new Set([null, "AVAILABLE", "DEFAULT", "NOT_AVAILABLE", "REQUIRED"])
    );
    expect(
      rows.find((item) => item.installation_policy === "DEFAULT")
    ).toMatchObject({ enabled: true, can_toggle: false });
    expect(rows.some((item) => item.pending_version_number)).toBe(true);
    expect(rows.some((item) => item.denied_review)).toBe(true);
    expect(rows.some((item) => item.published_version_number)).toBe(true);
  }
);

it("covers each plugin connection state and links needs to the right integration", () => {
  const needs = skills.flatMap((item) => item.plugin?.needs ?? []);
  expect(new Set(needs.map((need) => need.state))).toEqual(
    new Set([
      "connected",
      "not_connected",
      "not_available",
      "not_added",
      "not_supported",
    ])
  );
  for (const need of needs) {
    if (need.integration_id !== null) {
      expect(
        integrations.find((item) => item.id === need.integration_id)
      ).toMatchObject({ name: need.name, access: { state: need.state } });
    }
  }
});
