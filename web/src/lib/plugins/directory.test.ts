import { memberPluginEntries } from "@/lib/plugins/directory";
import { customFixture } from "@/lib/skills/__fixtures__/picker";

const skill = customFixture({
  id: "33333333-3333-4333-8333-333333333333",
  name: "report-writer",
  owner: { id: "u1", email: "me@example.com" },
});

test("each custom skill is one plugin, by name", () => {
  const entries = memberPluginEntries(
    [
      skill,
      { ...skill, source: "builtin", id: "builtin" },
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
    "report-writer",
  ]);
});
