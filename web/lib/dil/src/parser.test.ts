import { createDilParser, findComputation } from "./dilParser";
import { evaluateDil } from "./dilRuntime";

const texts = (source: string, state = new Map<string, number>()) =>
  evaluateDil(createDilParser()(source), state).views[0]?.children.map((v) =>
    v.children.map((c) => c.props.get("value")).join("")
  );

test("chooses the matching if, else if or else branch", () => {
  const source = (n: number) =>
    `<card title="T">{@body const n=${n}}{#if n<1}<text>low</text>{:else if n<5}<text>mid</text>{:else}<text>high</text>{/if}</card>`;
  expect(texts(source(0))).toEqual(["low"]);
  expect(texts(source(3))).toEqual(["mid"]);
  expect(texts(source(9))).toEqual(["high"]);
});

test.each([
  "<card><text>x</card>",
  "</card>",
  "<card>{:else}</card>",
  "<card>{#if true}{:else}{:else if false}{/if}</card>",
  "<card>{#if true}{:else}{:else}{/if}</card>",
  "<card>{@body let n=1}</card>",
  "<card>{@body const [a,b]=[1,2]}</card>",
  "<card>{@body const [a,setA]=DIL.useState()}</card>",
  "<card>{@body const {a}={a:1}}</card>",
  '<card title="x" title="y"></card>',
  "<card><text>",
])("rejects malformed source %#", (source) => {
  expect(() => createDilParser()(source)).toThrow();
});

test("keeps a partial stream open and ignores comments", () => {
  const parse = createDilParser();
  const tree = parse('<card title="T"><!-- note --><text>Hi</text><me', true);
  expect(tree.children[0]?.children.map((c) => c.tag)).toEqual(["text"]);
  expect(parse('<card title="T"><text>Hi</text></card>')).toEqual(
    createDilParser()('<card title="T"><text>Hi</text></card>')
  );
});

test("finds the first computation in a source", () => {
  expect(findComputation("<card><text>x</text></card>")).toBe(-1);
  expect(
    findComputation("<card>{@body const a=1}<compute>return {a}</compute>")
  ).toBe(23);
  expect(findComputation("<card>{@body const a=[]; return {a}}</card>")).toBe(
    6
  );
  expect(
    findComputation("<card><compute>return {}</compute>{@body return {b:1}}")
  ).toBe(6);
  expect(findComputation("<card>{@body const f=()=>{return 1}}")).toBe(-1);
});

test("reads a body block with statements and a return as a computation", () => {
  const tree = createDilParser()(
    '<card title="T">{@body const a=[1]; return {a}}</card>'
  );
  expect(tree.children[0]?.children[0]?.tag).toBe("#compute");
});
