import { groupPlugins } from "@/lib/customize/plugins";
import type { MemberPluginEntry } from "@/lib/plugins/directory";
import { customFixture } from "@/lib/skills/__fixtures__/picker";

const ME = "me@example.com";

function entry(over: Partial<MemberPluginEntry>): MemberPluginEntry {
  return {
    id: "plugin",
    name: "plugin",
    description: null,
    section: "shared",
    ownerEmail: null,
    marketplace: null,
    skill: customFixture({ enabled: true }),
    ...over,
  };
}

const ENTRIES = [
  entry({ id: "mine-published", section: "organization", ownerEmail: ME }),
  entry({
    id: "org",
    section: "organization",
    ownerEmail: "admin@example.com",
  }),
  entry({ id: "shared", section: "shared", ownerEmail: "other@example.com" }),
  entry({
    id: "synced",
    section: "marketplace",
    ownerEmail: ME,
    marketplace: {
      id: "m1",
      name: "Team Tools",
      kind: "github",
      repository: "team/tools",
      personal: false,
    },
  }),
  entry({ id: "private", section: "private", ownerEmail: "other@example.com" }),
  entry({
    id: "off",
    name: "reports",
    section: "shared",
    ownerEmail: "other@example.com",
    skill: customFixture({
      enabled: false,
      group_summaries: [
        {
          group_id: 1,
          group_name: "Design",
          permission: "VIEWER",
          installation_policy: null,
        },
      ],
    }),
  }),
  entry({
    id: "kit",
    name: "writing-kit",
    section: "shared",
    ownerEmail: "other@example.com",
    skill: customFixture({
      enabled: true,
      kind: "plugin",
      plugin: {
        manifest: null,
        skills: [
          {
            path: "skills/draft-memo",
            name: "draft-memo",
            description: "Drafts a memo.",
          },
        ],
        needs: [],
        hooks: [],
      },
    }),
  }),
];

function ids(
  options: {
    status?: "all" | "on" | "off";
    query?: string;
  } = {}
) {
  const groups = groupPlugins(ENTRIES, {
    userEmail: ME,
    query: options.query ?? "",
    status: options.status ?? "all",
    locale: "en",
  });
  return {
    mine: groups.mine.map((plugin) => plugin.id),
    organization: groups.organization.map((plugin) => plugin.id),
    shared: groups.shared.map((plugin) => plugin.id),
    marketplace: groups.marketplace.map((plugin) => plugin.id),
    private: groups.private.map((plugin) => plugin.id),
  };
}

test("the user's own plugins stay in Created by you after a publish", () => {
  expect(ids()).toEqual({
    mine: ["mine-published"],
    organization: ["org"],
    shared: ["shared", "off", "kit"],
    marketplace: ["synced"],
    private: ["private"],
  });
});

test("the status filter follows the switch and the search matches names", () => {
  expect(ids({ status: "off" }).shared).toEqual(["off"]);
  expect(ids({ query: "REPORTS" })).toEqual({
    mine: [],
    organization: [],
    shared: ["off"],
    marketplace: [],
    private: [],
  });
});

test("the search also matches the owner and the shared groups", () => {
  expect(ids({ query: "admin@example" }).organization).toEqual(["org"]);
  expect(ids({ query: "design" }).shared).toEqual(["off"]);
});

test("the search matches a plugin's marketplace name", () => {
  expect(ids({ query: "team tools" }).marketplace).toEqual(["synced"]);
});

test("the search matches the names of the skills in a plugin", () => {
  expect(ids({ query: "DRAFT-MEMO" })).toEqual({
    mine: [],
    organization: [],
    shared: ["kit"],
    marketplace: [],
    private: [],
  });
});
