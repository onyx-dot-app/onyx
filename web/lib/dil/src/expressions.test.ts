import {
  Evaluator,
  array,
  expression,
  finite,
  requireValue,
  scalar,
  type Scope,
  type Value,
} from "./expressions";

const scope: Scope = new Map<string, Value>([
  ["n", 4],
  ["name", "Ada"],
  ["rows", [1, 2, 3]],
  ["obj", new Map<string, Value>([["a", 1]])],
  ["none", null],
]);
const evaluate = (source: string, local: Scope = scope) =>
  new Evaluator().run(expression(source), local);

test.each<[string, Value]>([
  ["min(3, 1, 2)", 1],
  ["max(3, 1, 2)", 3],
  ["sum(1, 2, 3)", 6],
  ["avg(2, 4)", 3],
  ["round(2.345, 2)", 2.35],
  ["round(2.5)", 3],
  ["ceil(1.2)", 2],
  ["floor(1.8)", 1],
  ["sqrt(9)", 3],
  ["abs(-2)", 2],
  ["pow(2, 3)", 8],
  ["round(sin(0) + cos(0))", 1],
  ["round(atan2(1, 1) * 4, 4)", 3.1416],
  ["Math.round(Math.PI * 100) / 100", 3.14],
  ["Math.max(...rows)", 3],
  ["-n + +2", -2],
  ["!n", false],
  ["n % 3", 1],
  ["n ** 2", 16],
  ["n == 4 && n != 5 && n >= 4 && n <= 4", true],
  ["n > 5 || n < 3", false],
  ["none ?? 'empty'", "empty"],
  ["n > 2 ? 'big' : 'small'", "big"],
  ["`${name} has ${n}`", "Ada has 4"],
  ["name + 1", "Ada1"],
  ["({ 'k': n, j: 2 }).k", 4],
  ["obj.a + obj['a']", 2],
  ["rows.length", 3],
  ["rows[5] ?? 0", 0],
  ["Object.keys(obj).join()", "a"],
  ["Object.values(obj)[0]", 1],
  ["Object.entries(obj)[0][1]", 1],
  ["name.toUpperCase() + name.toLowerCase()", "ADAada"],
  ["(1234.5).toLocaleString()", "1,234.5"],
  ["(2).toFixed()", "2"],
  ["rows.slice(1, 2)[0]", 2],
  ["rows.indexOf(3)", 2],
  ["rows.at(-1)", 3],
  ["rows.join()", "1,2,3"],
  ["rows.concat([4], [5]).length", 5],
  ["rows.find(x => x > 1)", 2],
  ["rows.find(x => x > 9)", null],
  ["rows.filter(x => x > 1).length", 2],
  ["rows.map((x, i) => x * i)[2]", 6],
  ["rows.reduce((a, x) => a + x, 10)", 16],
  ["Array.from(rows, x => x * 2)[2]", 6],
  ["Array.from({length: 2})[1]", null],
  ["inputs.n", 4],
])("evaluates %s", (source, expected) => {
  expect(evaluate(source)).toEqual(expected);
});

test.each([
  "round(1, 20)",
  "round(1, 0.5)",
  "unknown(1)",
  "missing",
  "/x/",
  "rows[9]",
  "({ [name]: 1 })",
  "({ get x() { return 1 } })",
  "Object.keys()",
  "Object.keys(rows)",
  "Object.keys(...rows)",
  "rows.map(async x => x)",
  "rows.map(({x}) => x)",
  "rows.map(x => { const y = 1; })",
  "rows.map(x => { let y = 1; return y })",
  "rows.map(x => { const [y] = [x]; return y })",
  "Array.from(rows, 2)",
  "Array.from({length: -1})",
  "rows.slice(...rows)",
  "(1).toFixed(11)",
  "rows.reverse()",
  "name.repeat(2)",
  "n++",
  "typeof n",
  "n in obj",
  "n & 1",
  "+'2'",
  "'x'.repeat(3000) + 'y'.repeat(3000)",
])("rejects %s", (source) => {
  expect(() => evaluate(source)).toThrow();
});

test("calls defined functions and rejects them as values", () => {
  const evaluator = new Evaluator();
  const fn = expression("(a, b) => a * b + n");
  if (fn.type !== "ArrowFunctionExpression") throw Error();
  const local = new Map(scope).set("mul", evaluator.define(fn, scope));
  expect(evaluator.run(expression("mul(2, 3)"), local)).toBe(10);
  expect(() => evaluator.run(expression("mul"), local)).toThrow();
});

test("stops after its evaluation budget", () => {
  const evaluator = new Evaluator();
  expect(() => evaluator.spend(25001)).toThrow("Evaluation limit");
});

test("checks values at the boundary", () => {
  expect(() => expression("1".repeat(4097))).toThrow();
  expect(() => expression("1) + (2")).toThrow();
  expect(() => finite(Infinity)).toThrow();
  expect(() => scalar(null)).toThrow();
  expect(() => scalar("x".repeat(2049))).toThrow();
  expect(() => array(Array(241).fill(0))).toThrow();
  expect(() => requireValue(null)).toThrow();
  expect(scalar(true)).toBe(true);
});

test("reading all inputs costs budget for each binding", () => {
  const evaluator = new Evaluator();
  const wide = new Map(Array.from({ length: 200 }, (_, i) => ["k" + i, i]));
  evaluator.spend(24700);
  expect(evaluator.run(expression("inputs.k0"), wide)).toBe(0);
  expect(() => evaluator.run(expression("inputs.k0"), wide)).toThrow(
    "Evaluation limit"
  );
});

test("inputs has the entry limit of other objects", () => {
  const scope = new Map(Array.from({ length: 241 }, (_, i) => ["k" + i, i]));
  expect(() => new Evaluator().run(expression("inputs.k0"), scope)).toThrow(
    "Object limit"
  );
});

test.each([
  ["[2,4].map((x,i,all)=>x/all.length)[0]", 1],
  ["[2,4].filter((x,i,all)=>i===all.length-1)[0]", 4],
  ["[2,4].find((x,i,all)=>x===all[1])", 4],
  ["[2,4].reduce((a,x,i,all)=>a+x/all.length,0)", 3],
])("a callback gets the array: %s", (source, value) => {
  expect(new Evaluator().run(expression(source), new Map())).toBe(value);
});

test("refuses a push to an array with a second name", () => {
  const source =
    "[1].reduce((a,x)=>{const b=a;a.push(x);a.push(b.length);return a},[])";
  expect(() => new Evaluator().run(expression(source), new Map())).toThrow(
    "Unsupported callback statement"
  );
});

test.each([
  ["Math.exp(0)+Math.log(1)+Math.log10(100)+Math.log2(8)", 6],
  ["Math.trunc(-1.5)+Math.sign(-3)+Math.cbrt(27)", 1],
  ["Math.round(Math.E*100)", 272],
  ["Array.from({length:2,0:7,1:8})[1]", 8],
])("evaluates %s", (source, value) => {
  expect(new Evaluator().run(expression(source), new Map())).toBe(value);
});

test("keeps the limits for text in another case and for the entries of an object", () => {
  const run =
    (source: string, scope = new Map()) =>
    () =>
      new Evaluator().run(expression(source), scope);
  expect(run("s.toUpperCase()", new Map([["s", "ß".repeat(1025)]]))).toThrow();
  const entries = Array.from({ length: 241 }, (_, i) => `k${i}:1`).join(",");
  expect(run(`({${entries}}).k240`)).toThrow("Object limit");
});

test("a long name of an object entry is too long, as any text", () => {
  const read = (length: number) => () =>
    new Evaluator().run(
      expression(`Object.keys({${"k".repeat(length)}:1})[0]`),
      new Map()
    );
  expect(read(2048)).not.toThrow();
  expect(read(2049)).toThrow();
});

test.each([
  ["round(1000000000000000,8)", 1e15],
  ["[[1,2],[3]].flat(0).length", 2],
  ["[[1,2],[3]].flat(1).length", 3],
  ["[1].map(x=>{const n=2;const y=n;return y})[0]", 2],
])("keeps the JavaScript result of %s", (source, value) => {
  const scope = new Map([["n", 10]]);
  expect(new Evaluator().run(expression(source), scope)).toBe(value);
});

test.each([
  ["[[[1]]].flat(2)", "Unsupported depth"],
  ["[1].map(x=>{const y=n;const n=2;return y})", "Unknown binding"],
])("refuses %s instead of a wrong result", (source, message) => {
  const scope = new Map([["n", 10]]);
  expect(() => new Evaluator().run(expression(source), scope)).toThrow(message);
});
