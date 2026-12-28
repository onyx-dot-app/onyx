import {
  memberPluginEntries,
  panelPluginSkills,
} from "@/lib/plugins/directory";
import {
  builtinFixture,
  customFixture,
} from "@/lib/skills/__fixtures__/picker";

const skill = customFixture({
  id: "33333333-3333-4333-8333-333333333333",
  name: "report-writer",
  owner: { id: "u1", email: "me@example.com" },
});

test("each skill is one plugin, by name", () => {
  const entries = memberPluginEntries(
    [
      skill,
      { ...skill, source: "builtin", id: "builtin", name: "deep-research" },
      {
        ...skill,
        id: "44444444-4444-4444-8444-444444444444",
        name: "audit",
        owner: { id: "u2", email: "other@example.com" },
      },
    ],
    "en"
  );
  expect(entries.map((entry) => entry.skill.name)).toEqual([
    "audit",
    "deep-research",
    "report-writer",
  ]);
});

test("the plugin pages read the built-in plugins, not the one-skill built-ins", () => {
  const builtIn = builtinFixture({ id: "research", kind: "plugin" });
  const list = {
    customs: [skill],
    builtins: [builtIn, builtinFixture({ id: "pptx" })],
    publish_action: "publish" as const,
  };
  const ids = (panel: "admin" | "customize") =>
    panelPluginSkills(list, panel).map(({ id }) => id);

  expect(ids("customize")).toEqual([skill.id, "research"]);
  builtIn.is_available = false;
  expect(ids("customize")).toEqual([skill.id]);
  expect(ids("admin")).toEqual([skill.id, "research"]);
});
