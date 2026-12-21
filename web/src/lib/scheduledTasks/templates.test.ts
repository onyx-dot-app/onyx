import { promptPlaceholders } from "@/lib/scheduledTasks/templates";

it("finds each bracketed placeholder once", () => {
  expect(
    promptPlaceholders(
      "News about [competitor names] in [your industry], then [competitor names] again."
    )
  ).toEqual(["[competitor names]", "[your industry]"]);
});

it("finds placeholders in other scripts", () => {
  expect(promptPlaceholders("[競合企業名] のニュース")).toEqual([
    "[競合企業名]",
  ]);
});

it("ignores Markdown links, check boxes and brackets without letters", () => {
  expect(
    promptPlaceholders("See [the docs](https://onyx.app). - [x] done [1] [ ]")
  ).toEqual([]);
});

it("ignores Markdown reference links and their definitions", () => {
  expect(
    promptPlaceholders(
      "Read [the guide][docs] for [your industry].\n[docs]: https://onyx.app"
    )
  ).toEqual(["[your industry]"]);
});

it("finds a placeholder before a colon with no link destination", () => {
  expect(promptPlaceholders("Topic [your topic]: summarize it")).toEqual([
    "[your topic]",
  ]);
  expect(promptPlaceholders("[your topic]:\nSummarize it")).toEqual([
    "[your topic]",
  ]);
});
