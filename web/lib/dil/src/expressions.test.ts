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
  evaluator.define("mul", fn, scope);
  expect(evaluator.run(expression("mul(2, 3)"), scope)).toBe(10);
  expect(() => evaluator.run(expression("mul"), scope)).toThrow();
  expect(() => evaluator.define("mul", fn, scope)).toThrow();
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
