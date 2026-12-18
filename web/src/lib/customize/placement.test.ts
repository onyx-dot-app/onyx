import {
  needsYouFirst,
  placeItem,
  PLACEMENT_SECTIONS,
} from "@/lib/customize/placement";
import {
  builtinFixture,
  customFixture,
  ORGANIZATION_LIBRARY,
} from "@/lib/skills/__fixtures__/picker";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import type { PluginNeedView } from "@onyx-ai/shared/api";
import { integrations, skills } from "@/lib/dev/catalogExamples";

const MARKETPLACE = {
  id: "acme",
  name: "Acme plugins",
  kind: "github" as const,
  repository: "acme/plugins",
  personal: false,
};

const own = { id: "me", email: "me@example.com" };
const colleague = { id: "maya", email: "maya@example.com" };

function skill(over: Parameters<typeof customFixture>[0]) {
  return placeItem({ kind: "skill", skill: customFixture(over) });
}

describe("skills and plugins", () => {
  test("a built-in is in Your skills, always on, from Onyx, with no Remove", () => {
    expect(placeItem({ kind: "skill", skill: builtinFixture() })).toEqual({
      section: "yours",
      active: true,
      needsYou: false,
      source: { kind: "onyx" },
      notes: [{ kind: "alwaysOn" }],
      primary: null,
      removable: false,
    });
  });

  test("a built-in that is not available is hidden", () => {
    expect(
      placeItem({
        kind: "skill",
        skill: builtinFixture({ is_available: false }),
      })
    ).toBeNull();
  });

  test("a Required org skill is active in Your skills, with no Remove", () => {
    const placed = skill({
      marketplace: ORGANIZATION_LIBRARY,
      required_for_user: true,
      can_toggle: false,
    });
    expect(placed).toMatchObject({
      section: "yours",
      active: true,
      source: { kind: "organization" },
      notes: [{ kind: "required" }],
      primary: null,
      removable: false,
    });
  });

  test("an org skill that is on (On by default or added) is in Your skills with Remove", () => {
    expect(skill({ marketplace: ORGANIZATION_LIBRARY })).toMatchObject({
      section: "yours",
      active: true,
      source: { kind: "organization" },
      notes: [],
      removable: true,
    });
  });

  test("an Available org skill that is off waits in From your organization with Add", () => {
    expect(
      skill({ marketplace: ORGANIZATION_LIBRARY, enabled: false })
    ).toMatchObject({
      section: "organization",
      active: false,
      primary: "enable",
      removable: false,
    });
  });

  test("the owner of an org library skill still reads From your organization", () => {
    expect(
      skill({
        marketplace: ORGANIZATION_LIBRARY,
        user_permission: "OWNER",
        owner: own,
      })?.source
    ).toEqual({ kind: "organization" });
  });

  test("a skill the user created is in Your skills on or off; off it is Not active with Add", () => {
    const off = skill({
      user_permission: "OWNER",
      owner: own,
      is_personal: true,
      enabled: false,
    });
    expect(off).toMatchObject({
      section: "yours",
      active: false,
      source: { kind: "you" },
      notes: [{ kind: "off" }],
      primary: "enable",
    });
  });

  test("a created skill notes Shared and Waiting for review", () => {
    expect(
      skill({
        user_permission: "OWNER",
        owner: own,
        is_personal: false,
        pending_version_number: 2,
      })?.notes
    ).toEqual([{ kind: "shared" }, { kind: "waitingForReview" }]);
  });

  test("a colleague's share is Shared by them, in From your organization until added", () => {
    expect(
      skill({
        user_permission: "VIEWER",
        owner: colleague,
        public_permission: null,
        enabled: false,
      })
    ).toMatchObject({
      section: "organization",
      source: { kind: "sharedBy", name: "maya@example.com" },
      primary: "enable",
    });
  });

  test("a marketplace item names its marketplace and repository and waits in From your marketplaces, company and personal alike", () => {
    expect(skill({ marketplace: MARKETPLACE, enabled: false })).toMatchObject({
      section: "marketplaces",
      source: {
        kind: "marketplace",
        id: "acme",
        name: "Acme plugins",
        repository: "acme/plugins",
        personal: false,
      },
    });
    expect(
      skill({
        marketplace: { ...MARKETPLACE, personal: true },
        enabled: false,
        user_permission: "OWNER",
      })?.section
    ).toBe("marketplaces");
  });

  test("the sections come in order: yours, the organization, the marketplaces, Onyx", () => {
    expect(PLACEMENT_SECTIONS).toEqual([
      "yours",
      "organization",
      "marketplaces",
      "onyx",
    ]);
  });

  test("an item the organization turned off for the user is hidden", () => {
    expect(
      skill({
        marketplace: ORGANIZATION_LIBRARY,
        enabled: false,
        can_toggle: false,
      })
    ).toBeNull();
  });

  test("an off item whose version has errors shows Has errors and no Add", () => {
    expect(
      skill({
        marketplace: ORGANIZATION_LIBRARY,
        enabled: false,
        can_toggle: false,
        is_valid: false,
      })
    ).toMatchObject({
      section: "organization",
      notes: [{ kind: "hasErrors" }],
      primary: null,
    });
  });

  test("a manager's view of an item they were not given is hidden", () => {
    expect(skill({ member_visible: false })).toBeNull();
  });

  test("a plugin that is on but needs an integration needs the user", () => {
    const need = {
      name: "Linear",
      supported: true,
      state: "not_connected",
      reason: "never_connected",
    } as PluginNeedView;
    const placed = placeItem({
      kind: "plugin",
      skill: customFixture({
        kind: "plugin",
        marketplace: ORGANIZATION_LIBRARY,
        plugin: { manifest: null, needs: [need], hooks: [], skills: [] },
      }),
    });
    expect(placed).toMatchObject({
      section: "yours",
      needsYou: true,
      notes: [{ kind: "needs", names: ["Linear"] }],
    });
  });
});

describe("integrations", () => {
  function integration(
    access: Parameters<typeof makeAccess>[0],
    over: Parameters<typeof makeMemberIntegration>[0] = {}
  ) {
    return placeItem({
      kind: "integration",
      integration: makeMemberIntegration({
        access: makeAccess(access),
        ...over,
      }),
    });
  }

  test("a connected Required integration is active with no Disconnect", () => {
    expect(
      integration({ state: "connected", reason: null, required: true })
    ).toMatchObject({
      section: "yours",
      active: true,
      notes: [{ kind: "required" }],
      removable: false,
    });
  });

  test("an org integration the user has not connected is in From your organization with Connect", () => {
    expect(integration({})).toMatchObject({
      section: "organization",
      primary: "connect",
    });
  });

  test("an expired sign-in is Not active in Your integrations with Reconnect", () => {
    expect(integration({ reason: "sign_in_expired" })).toMatchObject({
      section: "yours",
      active: false,
      needsYou: true,
      notes: [{ kind: "signInExpired" }],
      primary: "reconnect",
    });
  });

  test("an expired sign-in of a Required integration stays Required, with no Disconnect", () => {
    expect(
      integration({ reason: "sign_in_expired", required: true })
    ).toMatchObject({
      section: "yours",
      notes: [{ kind: "required" }, { kind: "signInExpired" }],
      primary: "reconnect",
      removable: false,
    });
    expect(integration({ reason: "sign_in_expired" })).toMatchObject({
      notes: [{ kind: "signInExpired" }],
      removable: true,
    });
  });

  test("an unfinished org setup shows where it is Required or the user had it before", () => {
    const needsAdmin = {
      section: "yours",
      active: false,
      notes: [{ kind: "adminMustFinishSetup" }],
      primary: null,
    };
    expect(
      integration({
        state: "not_available",
        reason: "missing_client",
        required: true,
        installation_policy: "REQUIRED",
        user_choice: null,
      })
    ).toMatchObject(needsAdmin);
    expect(
      integration({
        state: "not_available",
        reason: "missing_client",
        user_choice: true,
      })
    ).toMatchObject(needsAdmin);
    expect(
      integration({
        state: "not_available",
        reason: "missing_client",
        user_choice: null,
      })
    ).toBeNull();
    expect(
      integration({ state: "not_available", reason: "no_access" })
    ).toBeNull();
  });

  test("a Required org integration the user has not connected keeps Required in From your organization", () => {
    expect(integration({ required: true })).toMatchObject({
      section: "organization",
      notes: [{ kind: "required" }],
      primary: "connect",
    });
  });

  test("a personal integration with no sign-in is Active while on, and off it offers Connect, never Finish setup", () => {
    const own = { private_to_you: true, auth_mode: "none" as const };
    expect(
      integration({ reason: "never_connected", user_enabled: true }, own)
    ).toMatchObject({ section: "yours", active: true, primary: null });
    expect(
      integration({ reason: "never_connected", user_enabled: false }, own)
    ).toMatchObject({
      section: "yours",
      active: false,
      notes: [{ kind: "off" }],
      primary: "connect",
    });
  });

  test("a personal integration connected from Onyx's catalog is Onyx's, Personal", () => {
    expect(
      integration(
        { state: "connected", reason: null },
        { private_to_you: true, catalog_key: "linear", server_url: null }
      )
    ).toMatchObject({
      source: { kind: "onyx" },
      notes: [{ kind: "personal" }],
    });
  });

  test("a personal integration from Onyx's catalog never signed in is Personal, Not signed in", () => {
    expect(
      integration({}, { private_to_you: true, catalog_key: "linear" })
    ).toMatchObject({
      source: { kind: "onyx" },
      notes: [{ kind: "personal" }, { kind: "notSignedIn" }],
      primary: "finishSetup",
    });
  });

  test("a personal integration with no server is By you", () => {
    expect(
      integration({}, { private_to_you: true, server_url: null })?.source
    ).toEqual({ kind: "you" });
  });

  test("a personal integration with a server is By you; never signed in, it needs Finish setup", () => {
    expect(
      integration(
        {},
        { private_to_you: true, server_url: "https://mcp.example.com/sse" }
      )
    ).toMatchObject({
      section: "yours",
      active: false,
      source: { kind: "you" },
      notes: [{ kind: "notSignedIn" }],
      primary: "finishSetup",
    });
  });
});

test("needsYouFirst puts rows that need the user first, then active ones", () => {
  const placements = [
    skill({ marketplace: ORGANIZATION_LIBRARY, enabled: false }),
    skill({ marketplace: ORGANIZATION_LIBRARY }),
    placeItem({
      kind: "integration",
      integration: makeMemberIntegration({
        access: makeAccess({ reason: "sign_in_expired" }),
      }),
    }),
  ].flatMap((placement) => (placement ? [placement] : []));
  expect(
    needsYouFirst(placements, (placement) => placement).map(
      (placement) => placement.primary
    )
  ).toEqual(["reconnect", null, "enable"]);
});

describe("local examples", () => {
  test("seeded skills, plugins and integrations each get a valid place", () => {
    const places = [
      ...skills.map((skill) =>
        placeItem({ kind: skill.kind === "plugin" ? "plugin" : "skill", skill })
      ),
      ...integrations.map((integration) =>
        placeItem({ kind: "integration", integration })
      ),
    ].filter((placed) => placed !== null);
    expect(places.length).toBeGreaterThan(0);
    for (const placed of places)
      expect(PLACEMENT_SECTIONS).toContain(placed.section);
  });

  test("a seeded integration with an expired sign-in asks to reconnect in Your integrations", () => {
    const calendar = integrations.find((item) => item.name === "Calendar");
    expect(
      calendar && placeItem({ kind: "integration", integration: calendar })
    ).toMatchObject({
      section: "yours",
      needsYou: true,
      primary: "reconnect",
      notes: [{ kind: "signInExpired" }],
    });
  });
});
