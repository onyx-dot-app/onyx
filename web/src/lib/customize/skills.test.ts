import { listSkills, skillInstallState } from "@/lib/customize/skills";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";
import type { Skill } from "@/lib/skills/types";

const blocked = { enabled: false, can_toggle: false } as const;
const rawName = (skill: Skill) => skill.name;

test("a skill whose version has errors is listed with no action for anyone given it; one a manager was not given is left out", () => {
  const own = customFixture({
    id: "own",
    user_permission: "OWNER",
    ...blocked,
  });
  const shared = customFixture({
    id: "shared",
    user_permission: "EDITOR",
    ...blocked,
  });
  const notGiven = customFixture({
    id: "not-given",
    user_permission: "VIEWER",
    member_visible: false,
    ...blocked,
  });
  expect(
    listSkills(
      {
        builtins: [],
        customs: [own, shared, notGiven],
        publish_action: "publish",
      },
      new Set(),
      rawName,
      "en"
    )
  ).toEqual([
    { type: "skill", skill: own, state: "unavailable", name: own.name },
    { type: "skill", skill: shared, state: "unavailable", name: shared.name },
  ]);
});

test("a required skill is Required, and its skills keep its state", () => {
  const required = customFixture({
    id: "required",
    can_toggle: false,
    required_for_user: true,
  });
  const plugin = customFixture({
    id: "plugin",
    kind: "plugin",
    can_toggle: false,
    required_for_user: true,
    plugin: {
      manifest: null,
      skills: [{ path: "a", name: "a-skill", description: "" }],
      needs: [],
      hooks: [],
    },
  });
  expect(
    listSkills(
      { builtins: [], customs: [required, plugin], publish_action: "publish" },
      new Set(),
      rawName,
      "en"
    ).map((item) => item.state)
  ).toEqual(["required", "required"]);
});

test("a skill that is on and cannot be turned off stays installed, with no Uninstall", () => {
  expect(
    skillInstallState(customFixture({ enabled: true, can_toggle: false }))
  ).toBe("installedLocked");
  expect(
    skillInstallState(customFixture({ enabled: true, can_toggle: true }))
  ).toBe("installed");
});

test("a built-in sorts by its shown name", () => {
  const pptx = builtinFixture({ id: "builtin-pptx", name: "pptx" });
  const practice = customFixture({ id: "practice", name: "practice" });
  const shownName = (skill: Skill) =>
    skill.name === "pptx" ? "Presentations" : skill.name;
  expect(
    listSkills(
      { builtins: [pptx], customs: [practice], publish_action: "publish" },
      new Set([pptx.id]),
      shownName,
      "en"
    ).map((item) => item.name)
  ).toEqual(["practice", "Presentations"]);
});

test("a built-in plugin gives one row for each of its skills, always on", () => {
  const research = builtinFixture({
    id: "research",
    name: "deep-research",
    kind: "plugin",
    plugin: {
      manifest: null,
      needs: [],
      hooks: [],
      skills: [{ path: "skills/run", name: "run", description: "Research." }],
    },
  });
  const [entry] = research.plugin?.skills ?? [];
  expect(
    listSkills(
      { builtins: [research], customs: [], publish_action: "publish" },
      new Set(["research"]),
      rawName,
      "en"
    )
  ).toEqual([
    {
      type: "pluginSkill",
      plugin: research,
      entry,
      state: "alwaysOn",
      name: "run",
    },
  ]);
});
