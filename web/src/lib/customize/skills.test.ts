import { searchItems } from "@/lib/customize/catalog";
import {
  groupSkills,
  skillSearchText,
  type SkillListItem,
  type SkillListOptions,
} from "@/lib/customize/skills";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";
import type { SkillsList } from "@/lib/skills/types";

const ME = "user-me";

const OPTIONS: SkillListOptions = {
  userId: ME,
  chatBuiltInIds: new Set(["pptx"]),
  status: "all",
  locale: "en",
};

const LIST: SkillsList = {
  builtins: [
    builtinFixture({ id: "pptx", name: "pptx" }),
    builtinFixture({ id: "browser", name: "browser" }),
  ],
  customs: [
    customFixture({
      id: "mine",
      name: "notes",
      owner: { id: ME, email: "me@example.com" },
      published_version_number: 2,
    }),
    customFixture({
      id: "org",
      name: "weekly-report",
      owner: { id: "other", email: "other@example.com" },
      published_version_number: 1,
      enabled: false,
    }),
    customFixture({
      id: "shared",
      name: "release-notes",
      owner: { id: "other", email: "other@example.com" },
      published_version_number: null,
    }),
  ],
};

function idOf(item: SkillListItem): string {
  return item.type === "skill"
    ? item.skill.id
    : `${item.plugin.id}/${item.entry.path}`;
}

function ids({
  query = "",
  ...options
}: Partial<SkillListOptions> & { query?: string } = {}) {
  const groups = groupSkills(LIST, { ...OPTIONS, ...options });
  const search = (items: readonly SkillListItem[]) =>
    searchItems(items, query, "en", skillSearchText).map(idOf);
  return {
    mine: search(groups.mine),
    organization: search(groups.organization),
    shared: search(groups.shared),
    builtin: search(groups.builtin),
  };
}

test("groups by owner first, then by publish state", () => {
  expect(ids()).toEqual({
    mine: ["mine"],
    organization: ["org"],
    shared: ["shared"],
    builtin: ["pptx"],
  });
});

test("shows the built-ins that chat offers", () => {
  expect(ids({ chatBuiltInIds: new Set() }).builtin).toEqual([]);
  expect(ids({ chatBuiltInIds: new Set(["pptx", "browser"]) }).builtin).toEqual(
    ["browser", "pptx"]
  );
});

test("the status filter and the search narrow every group", () => {
  expect(ids({ status: "off" })).toEqual({
    mine: [],
    organization: ["org"],
    shared: [],
    builtin: [],
  });
  expect(ids({ query: "RELEASE" }).shared).toEqual(["shared"]);
  expect(ids({ query: "RELEASE" }).organization).toEqual([]);
});

test("a skill synced from a marketplace is grouped by its marketplace, not its owner", () => {
  const groups = groupSkills(
    {
      builtins: [],
      customs: [
        customFixture({
          id: "synced",
          name: "frontend-design",
          owner: { id: ME, email: "me@example.com" },
          marketplace: {
            id: "m1",
            name: "claude-code-plugins",
            kind: "github",
            repository: "anthropics/claude-code",
            personal: true,
          },
        }),
      ],
    },
    OPTIONS
  );
  expect(groups.mine).toEqual([]);
  expect(groups.marketplace.map(idOf)).toEqual(["synced"]);
});

test("an installed plugin's skills are From plugins; an uninstalled one's are with its source", () => {
  const plugin = (id: string, enabled: boolean) =>
    customFixture({
      id,
      name: `${id}-kit`,
      kind: "plugin",
      enabled,
      owner: { id: ME, email: "me@example.com" },
      plugin: {
        manifest: null,
        needs: [],
        skills: [
          { path: "skills/plan", name: "plan", description: "Plan." },
          { path: "skills/review", name: "review", description: "Review." },
        ],
      },
    });
  const groups = groupSkills(
    { builtins: [], customs: [plugin("on", true), plugin("off", false)] },
    OPTIONS
  );
  expect(groups.plugins.map(idOf)).toEqual([
    "on/skills/plan",
    "on/skills/review",
  ]);
  // The owner is the user, so the skills to install are under "mine".
  expect(groups.mine.map(idOf)).toEqual([
    "off/skills/plan",
    "off/skills/review",
  ]);
  expect(
    searchItems(
      groupSkills({ builtins: [], customs: [plugin("on", true)] }, OPTIONS)
        .plugins,
      "review",
      "en",
      skillSearchText
    ).map(idOf)
  ).toEqual(["on/skills/review"]);
});
