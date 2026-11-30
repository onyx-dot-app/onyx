import { stripMarkdown } from "@/lib/answerText/utils";

test.each([
  ["## Terminating early: no open TODO", "Terminating early: no open TODO"],
  ["**Run complete**: no action", "Run complete: no action"],
  ["an *important* note and _this_ too", "an important note and this too"],
  ["5 * 3 = 15", "5 * 3 = 15"],
  ["rename snake_case_name", "rename snake_case_name"],
  ["see [the doc](https://x.y/z) and `code`", "see the doc and code"],
  ["line one\n\nline two", "line one line two"],
])("stripMarkdown(%j) is %j", (input, expected) => {
  expect(stripMarkdown(input)).toBe(expected);
});
