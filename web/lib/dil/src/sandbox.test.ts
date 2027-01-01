import { createSandbox } from "./sandbox";
import { createDilParser } from "./dilParser";
import { evaluateDil } from "./dilRuntime";

let compute: Awaited<ReturnType<typeof createSandbox>>;
beforeAll(async () => {
  compute = await createSandbox();
});

it("recalculates a series from a changed slider value", () => {
  const tree = createDilParser()(`<card title="Forecast">
 <slider id="rate" min={1} max={100} value={10} />
 <compute>
 const series=[];
 for(let i=0;i<3;i++){series.push(inputs.rate*i);}
 return {series};
 </compute>
 <chart labels={["A","B","C"]}><series type="column" name="Sales" data={result.series}/></chart>
 </card>`);
  for (const n of [10, 75]) {
    const output = evaluateDil(
      tree,
      new Map([["rate", n]]),
      "",
      false,
      compute
    );
    expect(output.views[0]?.children[1]?.chart?.rows[0]?.data).toEqual([
      0,
      n,
      2 * n,
    ]);
  }
});
it("starts with an empty guest and no host bindings on every run", () => {
  compute("globalThis.secret=42; return {};", {});
  expect(
    compute(
      `return {types:[typeof secret,typeof fetch,typeof self,typeof window,typeof document,typeof process,typeof postMessage,typeof localStorage,typeof WebAssembly]}`,
      {}
    ).get("types")
  ).toEqual(Array(9).fill("undefined"));
});
it.each([
  "while(true){}",
  "throw new Error()",
  "return {x:Array(241).fill(1)}",
  "return {x:Infinity}",
  "return {x:'a'.repeat(65537)}",
  "return {x:new ArrayBuffer(16000000)}",
  "return {x:JSON.parse('['.repeat(16)+'1'+']'.repeat(16))}",
  "return 3",
  "return {x:inputs.bad()}",
  "function recurse(){recurse()} recurse()",
])("stops invalid or excessive computation %# and recovers", (code) => {
  expect(() => compute(code, {})).toThrow();
  expect(compute("return {ok:true}", {}).get("ok")).toBe(true);
});

it("supports the dashboard round helper in guest code", () => {
  expect(compute("return {n:round(1.348,1)}", {}).get("n")).toBe(1.3);
});

it("binds bare scalar names inside the guest without replacing builtins or locals", () => {
  const data = { capacity: 30, price: 7, Math: 4, "bad-name": 5 };
  expect(
    compute(
      "const price=2; return {n:Math.max(capacity,0)*price+inputs.price+inputs['bad-name']}",
      data
    ).get("n")
  ).toBe(72);
  expect(() => compute("return {capacity}", {})).toThrow();
});

it("exposes named outputs without overwriting a control", () => {
  const tree = createDilParser()(
    `<card title="Test"><slider id="rate" min={1} max={10} value={4}/><compute>return {rate:9,total:rate*2}</compute><metric label="Result" value={rate+total+result.rate}/></card>`
  );
  expect(
    evaluateDil(
      tree,
      new Map(),
      "",
      false,
      compute
    ).views[0]?.children[1]?.props.get("value")
  ).toBe(21);
});

const card = (body: string) =>
  evaluateDil(
    createDilParser()(`<card title="Test">${body}</card>`),
    new Map(),
    "",
    false,
    compute
  ).views[0]?.children ?? [];

it("returns top-level constants when a computation has no return", () => {
  const [metric] = card(`<compute>
const values = [40, 25, 15];
const total = sum(values);
</compute>
<metric label="Total" value={result.total}/>`);
  expect(metric?.props.get("value")).toBe(80);
});

it("gives computations the same helpers as expressions", () => {
  const [metric] =
    card(`<compute>return {top: round(max([1, 2.345]), 1), mean: avg([2, 4])};</compute>
<metric label="Top" value={result.top + result.mean}/>`);
  expect(metric?.props.get("value")).toBe(5.3);
});

it("runs a body block that returns values as a computation", () => {
  const [metric] = card(`{@body const a = 2; const b = 3; return {c: a * b};}
<metric label="C" value={result.c}/>`);
  expect(metric?.props.get("value")).toBe(6);
});

it("merges the results of several computation blocks", () => {
  const views = card(`<compute>return {a: 1};</compute>
<compute>return {b: 2};</compute>
<metric label="Sum" value={result.a + result.b}/>`);
  expect(views[0]?.props.get("value")).toBe(3);
});

it("takes separate numbers or one array in sum and avg, as expressions do", () => {
  const result = compute(
    "return {a:sum(1,2),b:sum([1,2]),c:avg(1,3),d:[[1,2],[3]].map(sum)}",
    {}
  );
  expect(Object.fromEntries(result)).toEqual({ a: 3, b: 3, c: 2, d: [3, 3] });
});

it("takes a result object with 240 entries and no more", () => {
  const run = (n: number) => () =>
    compute(
      `return {x:Object.fromEntries(Array.from({length:${n}},(_,i)=>["k"+i,i]))}`,
      {}
    );
  expect(run(240)).not.toThrow();
  expect(run(241)).toThrow("Object limit");
});
