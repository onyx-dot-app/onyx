import fs from "fs";
import path from "path";
import { createDilParser } from "@onyx-ai/dil/dilParser";
import { evaluateDil } from "@onyx-ai/dil/dilRuntime";

// The backend teaches models the card language with this file
// (backend/onyx/prompts/chat_prompts.py:ANSWER_CARD_GUIDANCE).
const prompt = fs.readFileSync(
  path.resolve(
    __dirname,
    "../../../../../backend/onyx/prompts/answer_cards.md"
  ),
  "utf8"
);

test("the example card in the backend prompt parses at every streaming prefix", () => {
  const source = prompt.split("```dil")[1]?.split("```")[0]?.trim() ?? "";
  expect(source).toContain("<card");
  const parse = createDilParser();
  for (let i = 0; i < source.length; i++)
    evaluateDil(parse(source.slice(0, i), true), new Map(), "", true);
  const tree = parse(source);
  expect(tree).toEqual(createDilParser()(source));
  const card = evaluateDil(tree, new Map([["rate", 30]])).views[0];
  expect(
    card?.children.find((x) => x.tag === "chart")?.chart?.rows[0]?.data
  ).toEqual([24000, 28500]);
});

test.each(
  [
    ...prompt.matchAll(
      /<(heatmap|gantt|funnel|donut|choose|input|toggle|compute)\b[^\n]*?(?:\/>|<\/compute>)/g
    ),
  ].map((m) => [m[1], m[0]])
)("the prompt's %s snippet is valid card source", (_, snippet) => {
  expect(() =>
    createDilParser()(`<card title="T">${snippet}</card>`)
  ).not.toThrow();
});
