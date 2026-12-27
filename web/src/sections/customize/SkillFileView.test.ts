import {
  readableText,
  skillFilePath,
} from "@/sections/customize/SkillFileView";

test.each([
  ["SKILL.md", "charts.md", "charts.md"],
  ["SKILL.md", "./scripts/lint.py", "scripts/lint.py"],
  ["SKILL.md", "editing.md#icons", "editing.md"],
  ["SKILL.md", "editing.md?raw=1", "editing.md"],
  ["SKILL.md", "my%20notes.md", "my notes.md"],
  ["references/guide.md", "../charts.md", "charts.md"],
  ["references/guide.md", "api.md", "references/api.md"],
])("a link in %s to %s names %s", (from, href, path) => {
  expect(skillFilePath(from, href)).toBe(path);
});

test.each([
  ["SKILL.md", "../outside.md"],
  ["SKILL.md", "/app/settings"],
  ["SKILL.md", "#choosing-a-template"],
  ["SKILL.md", "https://example.com/charts.md"],
  ["SKILL.md", "mailto:team@example.com"],
  ["SKILL.md", ""],
])("a link in %s to %s names no file of the skill", (from, href) => {
  expect(skillFilePath(from, href)).toBeNull();
});

test("only a JSON file on one line is indented", () => {
  expect(readableText("plugin.json", '{"name":"kit","tags":["a"]}\n')).toBe(
    '{\n  "name": "kit",\n  "tags": [\n    "a"\n  ]\n}'
  );
  expect(readableText("notes.md", '{"name":"kit"}')).toBe('{"name":"kit"}');
});
