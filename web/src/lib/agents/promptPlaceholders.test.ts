import { previewPlaceholder } from "@/lib/agents/promptPlaceholders";

it("previews the date as the backend writes it, in the browser's time zone", () => {
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const now = new Date(2026, 11, 7, 9, 30);

  expect(
    previewPlaceholder("agent", "{{CURRENT_DATETIME}}", undefined, now)
  ).toEqual({
    kind: "value",
    value: `Monday December 07, 2026 (${timeZone})`,
  });
});

it("previews a user placeholder with the caller's value, spaces allowed", () => {
  expect(
    previewPlaceholder("agent", "{{ user.city }}", { city: "Berlin" })
  ).toEqual({
    kind: "value",
    value: "Berlin",
  });
  expect(previewPlaceholder("agent", "{{user.city}}", {})).toEqual({
    kind: "empty",
  });
});
