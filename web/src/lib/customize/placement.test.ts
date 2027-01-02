import type { AgentUserState } from "@onyx-ai/shared/api";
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
import { agents, integrations, skills } from "@/lib/dev/catalogExamples";
import type { MinimalAgent } from "@/lib/agents/types";
import { makeAgent } from "@tests/setup/agentTestUtils";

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
    expect(
      placeItem({
        kind: "skill",
        skill: builtinFixture({ is_available: false }),
      })
    ).toBeNull();
  });

  const ORG = { marketplace: ORGANIZATION_LIBRARY };
  const CREATED = { user_permission: "OWNER" as const, owner: own };
  test.each<[string, Parameters<typeof customFixture>[0], object | null]>([
    [
      "a Required org skill is active in Your skills, with no Remove",
      { ...ORG, required_for_user: true, can_toggle: false },
      {
        section: "yours",
        active: true,
        source: { kind: "organization" },
        notes: [{ kind: "required" }],
        primary: null,
        removable: false,
      },
    ],
    [
      "an org skill that is on is in Your skills with Remove",
      ORG,
      {
        section: "yours",
        active: true,
        source: { kind: "organization" },
        notes: [],
        removable: true,
      },
    ],
    [
      "an Available org skill that is off waits in From your organization with Add",
      { ...ORG, enabled: false },
      {
        section: "organization",
        active: false,
        primary: "enable",
        removable: false,
      },
    ],
    [
      "the owner of an org library skill that is off reads From your organization, Not active in Your skills",
      { ...ORG, ...CREATED, enabled: false },
      {
        section: "yours",
        active: false,
        source: { kind: "organization" },
        notes: [{ kind: "off" }],
        primary: "enable",
      },
    ],
    [
      "an enabled skill whose version has errors is Not active in Your skills",
      { ...ORG, is_valid: false },
      { section: "yours", active: false, notes: [{ kind: "hasErrors" }] },
    ],
    [
      "a created skill that is off is Not active in Your skills with Add",
      { ...CREATED, is_personal: true, enabled: false },
      {
        section: "yours",
        active: false,
        source: { kind: "you" },
        notes: [{ kind: "off" }],
        primary: "enable",
      },
    ],
    [
      "a created skill notes Shared and Waiting for review",
      { ...CREATED, is_personal: false, pending_version_number: 2 },
      { notes: [{ kind: "shared" }, { kind: "waitingForReview" }] },
    ],
    [
      "a colleague's share is Shared by them, in From your organization until added",
      { owner: colleague, public_permission: null, enabled: false },
      {
        section: "organization",
        source: { kind: "sharedBy", name: "maya@example.com" },
        primary: "enable",
      },
    ],
    [
      "a company marketplace item names its marketplace and repository",
      { marketplace: MARKETPLACE, enabled: false },
      {
        section: "marketplaces",
        source: { ...MARKETPLACE, kind: "marketplace" },
      },
    ],
    [
      "a personal marketplace item also waits in From your marketplaces",
      {
        marketplace: { ...MARKETPLACE, personal: true },
        enabled: false,
        user_permission: "OWNER",
      },
      { section: "marketplaces" },
    ],
    [
      "an off item whose version has errors shows Has errors and no Add",
      { ...ORG, enabled: false, can_toggle: false, is_valid: false },
      {
        section: "organization",
        notes: [{ kind: "hasErrors" }],
        primary: null,
      },
    ],
    [
      "an item the organization turned off for the user is hidden",
      { ...ORG, enabled: false, can_toggle: false },
      null,
    ],
    [
      "a manager's view of an item they were not given is hidden",
      { member_visible: false },
      null,
    ],
  ])("%s", (_, over, expected) => {
    const placed = skill(over);
    if (expected === null) expect(placed).toBeNull();
    else expect(placed).toMatchObject(expected);
  });

  test("the sections come in order: yours, the organization, the marketplaces, Onyx", () => {
    expect(PLACEMENT_SECTIONS).toEqual([
      "yours",
      "organization",
      "marketplaces",
      "onyx",
    ]);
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
  const ADMIN_MUST_FINISH = {
    section: "yours",
    active: false,
    notes: [{ kind: "adminMustFinishSetup" }],
    primary: null,
  };
  const MISSING_CLIENT = {
    state: "not_available" as const,
    reason: "missing_client" as const,
  };
  const PERSONAL = { private_to_you: true };
  const NO_SIGN_IN = { private_to_you: true, auth_mode: "none" as const };

  test.each<
    [
      string,
      Parameters<typeof makeAccess>[0],
      Parameters<typeof makeMemberIntegration>[0],
      object | null,
    ]
  >([
    [
      "a connected Required integration is active with no Disconnect",
      { state: "connected", reason: null, required: true },
      {},
      {
        section: "yours",
        active: true,
        notes: [{ kind: "required" }],
        removable: false,
      },
    ],
    [
      "an org integration the user has not connected is in From your organization with Connect",
      {},
      {},
      { section: "organization", primary: "connect" },
    ],
    [
      "a Required org integration the user has not connected keeps Required in From your organization",
      { required: true },
      {},
      {
        section: "organization",
        notes: [{ kind: "required" }],
        primary: "connect",
      },
    ],
    [
      "an expired sign-in is Not active in Your integrations with Reconnect",
      { reason: "sign_in_expired" },
      {},
      {
        section: "yours",
        active: false,
        needsYou: true,
        notes: [{ kind: "signInExpired" }],
        primary: "reconnect",
        removable: true,
      },
    ],
    [
      "an expired sign-in of a Required integration stays Required, with no Disconnect",
      { reason: "sign_in_expired", required: true },
      {},
      {
        section: "yours",
        notes: [{ kind: "required" }, { kind: "signInExpired" }],
        primary: "reconnect",
        removable: false,
      },
    ],
    [
      "an unfinished org setup that is Required shows, still Required",
      {
        ...MISSING_CLIENT,
        required: true,
        installation_policy: "REQUIRED",
        user_choice: null,
      },
      {},
      {
        ...ADMIN_MUST_FINISH,
        notes: [{ kind: "required" }, { kind: "adminMustFinishSetup" }],
      },
    ],
    [
      "an unfinished org setup the user had before shows",
      { ...MISSING_CLIENT, user_choice: true },
      {},
      ADMIN_MUST_FINISH,
    ],
    [
      "an unfinished org setup the user never had is hidden",
      { ...MISSING_CLIENT, user_choice: null },
      {},
      null,
    ],
    [
      "an integration with no access is hidden",
      { state: "not_available", reason: "no_access" },
      {},
      null,
    ],
    [
      "a personal integration with no sign-in is Active while on",
      { reason: "never_connected", user_enabled: true },
      NO_SIGN_IN,
      { section: "yours", active: true, primary: null },
    ],
    [
      "a personal integration with no sign-in offers Connect while off, never Finish setup",
      { reason: "never_connected", user_enabled: false },
      NO_SIGN_IN,
      {
        section: "yours",
        active: false,
        notes: [{ kind: "off" }],
        primary: "connect",
      },
    ],
    [
      "a personal integration connected from Onyx's catalog is Onyx's, Personal",
      { state: "connected", reason: null },
      { ...PERSONAL, catalog_key: "linear", server_url: null },
      { source: { kind: "onyx" }, notes: [{ kind: "personal" }] },
    ],
    [
      "a personal integration from Onyx's catalog never signed in is Personal, Not signed in",
      {},
      { ...PERSONAL, catalog_key: "linear" },
      {
        source: { kind: "onyx" },
        notes: [{ kind: "personal" }, { kind: "notSignedIn" }],
        primary: "finishSetup",
      },
    ],
    [
      "a personal integration with no server is By you",
      {},
      { ...PERSONAL, server_url: null },
      { source: { kind: "you" } },
    ],
    [
      "a personal integration with a server is By you; never signed in, it needs Finish setup",
      {},
      { ...PERSONAL, server_url: "https://mcp.example.com/sse" },
      {
        section: "yours",
        active: false,
        source: { kind: "you" },
        notes: [{ kind: "notSignedIn" }],
        primary: "finishSetup",
      },
    ],
  ])("%s", (_, access, over, expected) => {
    const placed = placeItem({
      kind: "integration",
      integration: makeMemberIntegration({
        access: makeAccess(access),
        ...over,
      }),
    });
    if (expected === null) expect(placed).toBeNull();
    else expect(placed).toMatchObject(expected);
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
        placeItem({
          kind: skill.kind === "plugin" ? "plugin" : "skill",
          skill,
        })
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

describe("agents", () => {
  const base = makeAgent();
  type UserState = AgentUserState | undefined;
  const place = (over: Partial<MinimalAgent>, mine: boolean, s: UserState) =>
    placeItem({ kind: "agent", agent: { ...base, ...over }, mine, state: s });
  const state = (
    installation_policy: AgentUserState["installation_policy"],
    active: boolean
  ): AgentUserState => ({
    persona_id: base.id,
    installation_policy,
    active,
    can_toggle: installation_policy !== "REQUIRED",
  });

  test.each<[string, Partial<MinimalAgent>, boolean, UserState, object]>([
    [
      "an added agent of the user's is in Your agents, active, with Disable",
      { owner: own, is_public: false },
      true,
      state("AVAILABLE", true),
      {
        section: "yours",
        active: true,
        source: { kind: "you" },
        notes: [],
        primary: null,
        removable: true,
      },
    ],
    [
      "an own agent that is off stays in Your agents, Off, with Enable",
      { owner: own, is_public: true },
      true,
      state("AVAILABLE", false),
      {
        section: "yours",
        active: false,
        notes: [{ kind: "shared" }, { kind: "off" }],
        primary: "enable",
        removable: false,
      },
    ],
    [
      "a colleague's agent that is not added is From your organization, with Enable",
      { owner: colleague },
      false,
      state("AVAILABLE", false),
      {
        notes: [],
        section: "organization",
        source: { kind: "sharedBy", name: colleague.email },
        primary: "enable",
      },
    ],
    [
      "an agent whose owner the API hides is the organization's",
      { owner: { ...colleague, email: "" } },
      false,
      state("AVAILABLE", false),
      { section: "organization", source: { kind: "organization" } },
    ],
    [
      "a Required agent is in Your agents and cannot be disabled",
      { owner_group: { id: 3, name: "Support" } },
      false,
      state("REQUIRED", true),
      { section: "yours", notes: [{ kind: "required" }], removable: false },
    ],
    [
      "an On by default agent the user turned off goes back to its section",
      {},
      false,
      state("DEFAULT", false),
      { section: "onyx", source: { kind: "onyx" }, primary: "enable" },
    ],
    [
      "an added agent from Onyx moves to Your agents and keeps its source",
      {},
      false,
      state("AVAILABLE", true),
      {
        section: "yours",
        active: true,
        source: { kind: "onyx" },
        primary: null,
      },
    ],
  ])("%s", (_name, over, mine, userState, expected) => {
    expect(place(over, mine, userState)).toMatchObject(expected);
  });

  test("an agent the user cannot add is hidden", () => {
    expect(place({ owner: colleague }, false, undefined)).toBeNull();
  });

  test("an own agent shared with users or groups notes that it is shared", () => {
    const notes = (over: Partial<MinimalAgent>) =>
      place(over, true, state("AVAILABLE", true))?.notes ?? [];
    expect(notes({ is_public: false, is_shared: true })).toContainEqual({
      kind: "shared",
    });
    expect(notes({ is_public: false, is_shared: false })).not.toContainEqual({
      kind: "shared",
    });
    expect(notes({ is_public: false, is_shared: null })).not.toContainEqual({
      kind: "shared",
    });
  });

  test("a guest sees each agent in its From section, with no action or note", () => {
    const guestPlace = (over: Partial<MinimalAgent>) =>
      placeItem({
        kind: "agent",
        agent: { ...base, ...over },
        mine: false,
        state: undefined,
        guest: true,
      });
    const none = { active: false, notes: [], primary: null, removable: false };
    expect(guestPlace({ owner: colleague })).toEqual({
      ...none,
      section: "organization",
      needsYou: false,
      source: { kind: "sharedBy", name: colleague.email },
    });
    expect(guestPlace({})).toMatchObject({ ...none, section: "onyx" });
  });
});
