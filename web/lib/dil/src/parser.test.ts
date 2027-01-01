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

test("a computation without a return gives every name that it declares", () => {
  const tree = createDilParser()(
    "<card><compute>const [a,[b=1],,...c]=[1,[2],3,4]; const {d,e:{f},...g}={d:1,e:{f:2}}; function h(){}</compute></card>"
  );
  expect(tree.children[0]?.children[0]?.props.get("code")).toContain(
    "return {a,b,c,d,f,g,h};"
  );
});

test("a computation marker in a comment or a quoted value is not a computation", () => {
  const source =
    '<card title="<compute>">{/* <compute> */}<compute>return {}</compute></card>';
  expect(findComputation(source)).toBe(source.lastIndexOf("<compute>"));
  expect(findComputation('<card title="<compute>"></card>')).toBe(-1);
  expect(findComputation("<card><compute>const a=")).toBe(6);
  expect(findComputation("<card x=><compute>return {}</compute>")).toBe(-1);
});

test("comments in an expression or a body can hold quotes and braces", () => {
  expect(
    texts(
      `<card title="T">{@body // the plan's price\n const a=1; /* it's } */ const b=2;}<text>{a+b // it's\n}</text><text>{b // total}</text></card>`
    )
  ).toEqual(["3", "2"]);
  expect(() => createDilParser()("<card>{@body /* const a=1}")).toThrow();
});

test.each([
  ["an incomplete tag", "<text>one</text>{"],
  ["too many parts", "<text>one</text>" + "{1}".repeat(800)],
])("a card after one with %s does not read its parts", (_, broken) => {
  const parse = createDilParser();
  expect(() => parse(broken)).toThrow();
  const card = "<card><text>two</text></card>";
  expect(parse(card)).toEqual(createDilParser()(card));
});

test("reads a loop header with a long run of spaces in linear time", () => {
  const start = Date.now();
  expect(() =>
    createDilParser()("{#each " + " ".repeat(30000) + "x}{/each}")
  ).toThrow();
  expect(Date.now() - start).toBeLessThan(1000);
});

test("splits a loop header at its last as", () => {
  const [each] = createDilParser()(
    `{#each [" as "] as [ a , b ], i (a)}{a}{/each}`
  ).children;
  expect(each?.props.get("id")).toBe("[a,b]");
  expect(each?.props.get("index")).toBe("i");
});

test("a later card does not read the last text of one with a broken layout", () => {
  const parse = createDilParser();
  expect(() => parse("<card><text>Sa")).toThrow("Incomplete layout");
  const card = "<card><text>Sales</text></card>";
  expect(parse(card)).toEqual(createDilParser()(card));
});

test.each([
  ["{`a${`b}c`}`}", "ab}c"],
  ["{`${[1,2].map(x=>`<${x}>`).join('')}!`}", "<1><2>!"],
  ["{`}`}", "}"],
])("finds the end of the nested template %s", (source, text) => {
  expect(texts(`<card><text>${source}</text></card>`)).toEqual([text]);
});

test.each([
  'const r=/}/; return {x:r.test("}")};',
  'const r=/[/}]+/g; return {x:"a}".replace(r,"")};',
  "const half=4/2; const o={y:half/1}; return {x:o.y};",
])("finds the end of a block with the expression %s", (code) => {
  const [block] = createDilParser()(`{@body ${code}}<text>a</text>`).children;
  expect(block?.tag).toBe("#compute");
  expect(block?.props.get("code")).toContain(code);
});

test.each([`x (x[" as "])`, `x`])(
  "reads the loop header [1] as %s",
  (names) => {
    const [each] = createDilParser()(
      `{#each [1] as ${names}}{x}{/each}`
    ).children;
    expect(each?.props.get("id")).toBe("x");
  }
);
