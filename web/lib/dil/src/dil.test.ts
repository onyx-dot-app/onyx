import { createDilParser } from "./dilParser";
import { evaluateDil } from "./dilRuntime";
const run = (body: string) =>
  evaluateDil(
    createDilParser()('<card title="Test">' + body + "</card>"),
    new Map()
  );
const values = (body: string) =>
  run(body).views[0]?.children.map((v) => v.props.get("value"));
it.each([
  [
    `<chart labels={["Q1","Q2"]} unit="usd"><series type="line" name="Sales" data={[7,8]} /></chart><metric label="Total" unit="usd" value={s1_total} />`,
    [undefined, 15],
  ],
  [
    `{@body const rows=[{x:1},{x:2},{x:3}]}{@body const large=rows.filter(r=>r.x>1).map(r=>r.x*2)}<metric label="Sum" value={large.reduce((a,b)=>a+b,0)} />`,
    [10],
  ],
  ['<metric label="Seconds" value={round(1.348,1)} />', [1.3]],
  [
    `{@body const totals=[2,3,6].reduce((a,x,i)=>[...a,(a[i-1]||0)+x],[])}<metric value={totals[2]}/>`,
    [11],
  ],
  [
    `<metric label="Count" value={qty}/><slider id="qty" min={1} max={5} defaultValue={3}/><choose id="group" options={["X","Y"]} default="Y"/>`,
    [3, 3, "Y"],
  ],
  [
    `<metric label="Cost" unit="usd" value={"$"+(1234).toFixed(2)}/><metric label="Rate" unit="percent" value="25%"/>`,
    [1234, 25],
  ],
  [
    `{@body const pairs=[["A",1],["B",2]]}{#each pairs as [name, n]}<metric label={name} value={n}/>{/each}`,
    [1, 2],
  ],
  [
    `{@body const pairs=[["A",1],["B",2]]}{@each pairs as [name, n]}<metric label={name} value={n}/>{/each}`,
    [1, 2],
  ],
  ['{#for x, i in [5,6]}<metric label="X" value={x*10+i}/>{/for}', [50, 61]],
  [
    `<choose id="plan" label="Plan" options={["Basic","Pro"]} values={[1,2]} value={2}/><metric label="Plan" value={inputs.plan * 10}/>`,
    [2, 20],
  ],
])("evaluates card %#", (body, expected) =>
  expect(values(body)).toEqual(expected)
);
it("handles multiline tabs", () => {
  const r = run(
    '<tab label="Fixed">\nStable cost.\nHigher floor.\n</tab><tab label="Variable">Market rate.</tab>'
  );
  expect(r.views[0]?.children).toHaveLength(2);
});
it.each([
  "<button onClick={alert(1)} />",
  "<script>evil</script>",
  "<metric value={window.open()} />",
  "<text>{this}</text>",
  "<text>{[1].constructor}</text>",
  "<text>{({}).__proto__}</text>",
  "<text>{1/0}</text>",
  "<text>{(n=2)}</text>",
  '<text>{fetch("https://example.org")}</text>',
  '<slider id="x" min={0} max={1} step={0}/>',
  '<chart labels={["Q1","Q2"]}><series name="A" type="line" data={[1]}/></chart>',
  "<box>".repeat(25) + "</box>".repeat(25),
  "<text>x</text>".repeat(400),
  "{#each [" +
    "1,".repeat(100) +
    "] as x}{#each [" +
    "1,".repeat(100) +
    "] as y}<text>{x*y}</text>{/each}{/each}",
])("rejects invalid or unbounded input %#", (body) =>
  expect(() => run(body)).toThrow()
);
it("does not reuse partial tokens after a parse error", () => {
  const parse = createDilParser();
  expect(() => parse("<text>Bad</text><card title=>")).toThrow();
  expect(parse("<text>Good</text>")).toEqual(
    createDilParser()("<text>Good</text>")
  );
});

it("links a selector by id to an earlier state and updates dependent series", () => {
  const parse = createDilParser();
  const root = parse(`<card title="Orders">
 {@body const [region,setRegion]=DIL.useState("West")}
 {@body const sales=region==="West"?[5,7]:[8,9]}
 <choose id="region" label="Region" options={["East","West"]} />
 <metric value={sum(sales)} label="Total" />
 </card>`);
  const initial = evaluateDil(root, new Map()).views[0]?.children;
  expect(initial?.[0]?.props.get("value")).toBe("West");
  expect(initial?.[1]?.props.get("value")).toBe(12);
  expect(
    evaluateDil(
      root,
      new Map([["region", "East"]])
    ).views[0]?.children[1]?.props.get("value")
  ).toBe(17);
});

test("honors a named stack and rejects multiple unsupported stacks", () => {
  const graph = (id: string) =>
    `<chart labels={["Jan","Feb"]}><series name="A" type="column" stack="plant" data={[2,3]} /><series name="B" type="column" stack="${id}" data={[4,5]} /></chart>`;
  expect(
    run(graph("plant")).views[0]?.children[0]?.chart?.rows.map((x) => x.kind)
  ).toEqual(["stack", "stack"]);
  expect(() => run(graph("other"))).toThrow();
});

it.each([
  '<image href="https://example.org"/>',
  "<foreignObject />",
  '<path d="M0 0" fill="url(#external)" />',
  '<circle style="display:none" />',
  '<rect onload="run()" />',
  '<g dangerouslySetInnerHTML="x"/>',
  '<text>{Math.constructor("x")}</text>',
  "<text>{`value ${window.location}`}</text>",
  '<svg viewBox="0 0 100 100"/>',
])("rejects unsupported drawing content %#", (body) => {
  expect(() => run('<svg viewBox="0 0 400 200">' + body + "</svg>")).toThrow();
});

it("keeps compute source opaque and passes only scalar bindings to the runtime", () => {
  const source = `<card title="Simulation"><slider id="rate" min={1} max={100} value={8}/>
 {@body const privateArray=[1,2]}
 <compute>let n=0; for (let i=0;i<inputs.rate;i++) {n++;} return {n};</compute>
 <metric label="Output" value={result.n}/></card>`;
  const parse = createDilParser();
  const tree = parse(source);
  expect(() => evaluateDil(tree, new Map())).toThrow();
  const compute = jest.fn(() => new Map([["n", 42]]));
  const output = evaluateDil(tree, new Map([["rate", 42]]), "", false, compute);
  expect(compute).toHaveBeenCalledWith(
    expect.stringContaining("i<inputs.rate"),
    { rate: 42 }
  );
  expect(output.views[0]?.children[1]?.props.get("value")).toBe(42);
});

it("binds playback and emits atomic click and hover updates", () => {
  const card = run(`{@body const [x,setX]=DIL.useState(5)}
 {@body const [y,setY]=DIL.useState(8)}
 <timeline id="month" label="Month" min={0} max={12} duration={4000}/>
 <svg viewBox="0 0 100 50"><circle cx={x} cy={y} r={month+1} dragX={setX} minX={0} maxX={100}/>
 <g onHover={()=>setX(20)} onClick={()=>{setX(25);setY(12)}} /></svg>`)
    .views[0];
  const marks = card?.children[1]?.children;
  expect(marks?.[0]?.drawing?.r).toBe(1);
  expect(marks?.[1]?.click).toEqual([
    ["x", 25],
    ["y", 12],
  ]);
  expect(marks?.[1]?.hover).toEqual([["x", 20]]);
});
it.each([
  "<button onClick={()=>{setX(5);alert(1)}}/>",
  "<button onClick={()=>{x=3}}/>",
  "<button onClick={()=>setX(...[5])}/>",
  "<button onClick={()=>setX(n=>{return n+1})}/>",
  "<button onClick={()=>setX((a,b)=>a)}/>",
  '<svg viewBox="0 0 20 20"><g onHover={foo}/></svg>',
  '<timeline id="t" min={0} max={5} duration={0}/>',
  '<svg viewBox="0 0 20 20"><circle dragX={setX} minX={20} maxX={0}/></svg>',
])("limits event actions and timing %#", (body) =>
  expect(() => run("{@body const [x,setX]=DIL.useState(1)}" + body)).toThrow()
);

it.each([
  '<circle r="-2"/>',
  '<rect width="-1" height="8"/>',
  '<polyline points="0,0 4"/>',
  '<polygon points="0,0 10,10"/>',
  '<path d="M0,0 L NaN,1"/>',
  '<path d="M0 0 L10"/>',
  "<line opacity={1.5}/>",
  '<g transform="translate(0,0,0)"/>',
])("rejects invalid geometry %#", (shape) => {
  expect(() => run('<svg viewBox="0 0 600 200">' + shape + "</svg>")).toThrow();
});
it("reads several declarations in one body without evaluating statements", () => {
  const result =
    run(`{@body const [n,setN]=DIL.useState(3); const name="a;b"; const total=n*2}
 <!-- computed metric --><metric label={name} value={total}/>`);
  expect(result.views[0]?.children[0]?.props.get("value")).toBe(6);
  expect(() => run("{@body const n=1; alert(n)}")).toThrow();
});

it("accepts JSX comments, shorthand stacks and storage units", () => {
  const card = run(
    `{/* It's a stack */}<chart labels={["A"]} unit="GB"><series name="Hot" type="column" data={[2]} stack /></chart>`
  ).views[0];
  expect(card?.children[0]?.chart?.rows[0]).toMatchObject({
    kind: "stack",
    format: "GB",
  });
});
it("finds a record without exposing host methods", () => {
  const card = run(
    `{@body const rows=[{id:1,v:4},{id:2,v:9}]}<metric label="Value" value={rows.find(r=>r.id===2).v} unit="USD"/>`
  ).views[0];
  expect(card?.children[0]?.props.get("value")).toBe(9);
  expect(card?.children[0]?.props.get("unit")).toBe("usd");
});
it("drops optional SVG pointer hints without forwarding CSS", () => {
  const svg = run(
    `<svg viewBox="0 0 100 100" style="width:100%; height:auto;"><circle r={3} style="cursor: pointer;" cursor="pointer" title="Point"/></svg>`
  ).views[0]?.children[0];
  expect(svg?.children[0]?.drawing).toEqual({ r: 3 });
});

it.each([
  ["Math.max(...[1,4,3])", 4],
  ["[2,3,4].slice(1).indexOf(4)", 1],
  ["[2,3,4].reduce((a,x)=>a+x)", 9],
  [
    "[1,2,3].reduce((a,x)=>{const next=a[a.length-1]+x;return [...a,next]},[0]).at(-1)",
    6,
  ],
  ["[1,2,3].reduce((a,x)=>{a.push(a[a.length-1]+x);return a},[0]).at(-1)", 6],
  ["[1,2].concat([3]).join('-')", "1-2-3"],
  ["(31/8).toFixed(2)", "3.88"],
  ["Array.from({length:4},(_,i)=>i*2)[3]", 6],
  ["[[1,2],[3]].flat().length", 3],
  ["[10,9,2].sort((a,b)=>a-b)[0]", 2],
  ["[10,9,2].sort()[0]", "10"],
  ["[2,3].map(x=>{const y=x*3;return y+1})[1]", 10],
])("evaluates bounded data expression %s", (expr, expected) => {
  expect(
    run(
      `{@body const answer=${expr}}<text>{answer}</text>`
    ).views[0]?.children[0]?.children[0]?.props.get("value")
  ).toBe(expected);
});

it.each([
  "Array.from({length:241})",
  "Array.from({length:1e9})",
  "Array.from({length:4}).constructor",
  "[1].map(x=>{window.alert(x);return x})",
  "[1].reduce((a,x)=>{a.push(x);return a},external)",
  "[1].map(x=>{x=2;return x})",
  "(1).toFixed(999)",
  "[...Array.from({length:240}),1]",
  "[1].join('x'.repeat(3000))",
])("rejects unsafe or unbounded array callbacks %s", (expr) => {
  expect(() => run(`{@body const external=[];const answer=${expr}}`)).toThrow();
});

it("inherits chart type, keeps stacked columns contiguous and normalizes an empty unit", () => {
  const out = run(
    `<chart type="stackedColumn" labels={["A"]} unit=""><series name="a" data={[1]}/><series name="b" data={[2]}/></chart>`
  );
  expect(
    out.views[0]?.children[0]?.chart?.rows.map((r) => [r.kind, r.format])
  ).toEqual([
    ["stack", "number"],
    ["stack", "number"],
  ]);
});

it("supports controlled change callbacks and functional setter updates", () => {
  const r = run(
    `{@body const [qty,setQty]=DIL.useState(3)}<slider label="Qty" min={0} max={10} value={qty} onChange={n=>setQty(n)}/><button label="Add" onClick={()=>setQty(prev=>prev+1)}/>`
  );
  expect(r.views[0]?.children[0]?.binding).toBe("qty");
  expect(r.views[0]?.children[1]?.click).toEqual([["qty", 4]]);
});
it.each(["n=>setQty(n+1)", "n=>setQty(another)", "n=>alert(n)"])(
  "rejects non-identity control handler %s",
  (handler) => {
    expect(() =>
      run(
        `{@body const [qty,setQty]=DIL.useState(3)}<slider label="Qty" min={0} max={10} value={qty} onChange={${handler}}/>`
      )
    ).toThrow();
  }
);

it("calls helper functions declared in a body block", () => {
  const r = run(`{@body const px=i=>70+i*10}
{@body const label=(a,b)=>a+" "+b}
<metric label={label("Week", 2)} value={px(3)}/>`);
  const metric = r.views[0]?.children[0];
  expect(metric?.props.get("value")).toBe(100);
  expect(metric?.props.get("label")).toBe("Week 2");
});

it("reads object entries and formats numbers with separators", () => {
  const r = run(`{@body const regions={North:3,South:4}}
{#each Object.entries(regions) as [name, n]}<text>{name}</text>{/each}
<metric label={(12500).toLocaleString()} value={Object.values(regions).length}/>`);
  const views = r.views[0]?.children ?? [];
  expect(views.at(-1)?.props.get("label")).toBe("12,500");
  expect(views.at(-1)?.props.get("value")).toBe(2);
});

it("reads an HTML table with a header row of th cells", () => {
  const r = run(
    "<table><tr><th>Stage</th><th>Count</th></tr><tr><td>Visits</td><td>10</td></tr></table>"
  );
  const table = r.views[0]?.children[0];
  expect(table?.props.get("columns")).toEqual(["Stage", "Count"]);
  expect(table?.props.get("rows")).toEqual([["Visits", "10"]]);
});

it("draws a chart given data with no series, and an unknown type as columns", () => {
  const r = run(`<chart type="line" labels={["A","B"]} data={[1,2]}/>
<chart labels={["A","B"]}><series type="bullet" data={[3,4]}/></chart>`);
  const [line, bullet] = r.views[0]?.children ?? [];
  expect(line?.chart?.rows[0]).toMatchObject({ kind: "trend", data: [1, 2] });
  expect(bullet?.chart?.rows[0]).toMatchObject({
    kind: "column",
    label: "Series 1",
  });
});

it("returns top-level declarations from a compute block with no return", () => {
  const tree = createDilParser()(
    '<card title="T"><compute>const a = 1; let b = 2;</compute></card>'
  );
  expect(tree.children[0]?.children[0]?.props.get("code")).toContain(
    "return {a,b};"
  );
});

it("accepts unquoted attribute values and keyed loops", () => {
  const r = run(
    `<svg viewBox="0 0 600 280">{#each [1,2] as n (n)}<rect x=20 y={n*10} width=40 height=8 fill="#2563eb"/>{/each}</svg>`
  );
  const rects = r.views[0]?.children[0]?.children ?? [];
  expect(rects.map((x) => x.drawing?.x)).toEqual([20, 20]);
  expect(rects.map((x) => x.drawing?.y)).toEqual([10, 20]);
});

it("maps a drag handle placed by a formula back to its value", () => {
  const r = run(`{@body const [n,setN]=DIL.useState(10)}
<svg viewBox="0 0 600 280"><circle cx={50 + n*12.5} cy={140} r={8} fill="#2563eb" dragX={setN} minX={50} maxX={550}/></svg>`);
  const drag = r.views[0]?.children[0]?.children[0]?.drag?.x;
  expect(drag).toMatchObject({ min: 0, max: 40, scale: 12.5, offset: 50 });
  expect(drag?.whole).toBe(true);
});

it("maps an arrow drag handler from pointer position to value", () => {
  const r = run(`{@body const [d,setD]=DIL.useState(20)}
<svg viewBox="0 0 600 280"><circle cx={40 + d*10.4} cy={140} r={8} fill="#2563eb" dragX={(x) => setD((x - 40) / 10.4)} minX={40} maxX={560}/></svg>`);
  const drag = r.views[0]?.children[0]?.children[0]?.drag?.x;
  expect(drag?.min).toBeCloseTo(0);
  expect(drag?.max).toBeCloseTo(50);
});

it("drops unknown presentation attributes but rejects risky ones", () => {
  const ok = run(
    '<svg viewBox="0 0 600 280"><rect x={1} y={1} width={5} height={5} filter="blur" vector-effect="none"/></svg>'
  );
  expect(ok.views[0]?.children[0]?.children[0]?.drawing).toMatchObject({
    x: 1,
  });
  expect(() =>
    run(
      '<svg viewBox="0 0 600 280"><rect x={1} y={1} width={5} height={5} xlink:href="x"/></svg>'
    )
  ).toThrow();
});

const form = (state: [string, string | number | boolean][] = []) =>
  evaluateDil(
    createDilParser()(`<card title="Trip"><text>{city}{visa}</text>
<input id="city" label="City"/><input id="people" label="People" type="number" value={2}/>
<input id="day" label="Day" type="date" value="next week"/><toggle id="visa" label="Visa"/>
<button label="Go" send={city+", "+people*2+", "+day+", "+visa}/></card>`),
    new Map(state)
  ).views[0]?.children;
it("sends the current values of a form", () => {
  expect(form()?.at(-1)?.send).toBe(", 4, , false");
  expect(
    form([
      ["city", "Rome"],
      ["people", 3],
      ["day", "2027-01-05"],
      ["visa", true],
    ])?.at(-1)?.send
  ).toBe("Rome, 6, 2027-01-05, true");
});
it.each([
  '<input id="n" label="N" type="number" value="many"/>',
  '<toggle id="t" label="T" value="yes"/>',
  '<button label="Go"/>',
])("rejects an invalid form part %s", (part) =>
  expect(() => run(part)).toThrow()
);

it("accepts tspans, quoted expressions, CSS grid columns and bold text", () => {
  const card = run(
    `{@body const n=4}<svg viewBox="0 0 100 100"><text x="{20+n}" y="5">Hi <tspan fill="#ff0000">you</tspan></text></svg>
<grid columns="200px 1fr"><text>**Owner:** Ana</text></grid><grid columns="repeat(3, 1fr)"><text>1</text></grid>`
  ).views[0]?.children;
  const label = card?.[0]?.children[0];
  expect(label?.drawing).toEqual({ x: 24, y: 5 });
  expect(label?.children[1]?.drawing).toEqual({ fill: "#ff0000" });
  expect(card?.[1]?.props.get("columns")).toBe(2);
  expect(card?.[2]?.props.get("columns")).toBe(3);
  expect(card?.[1]?.children[0]?.children.map((c) => c.tag)).toEqual([
    "strong",
    "literal",
  ]);
});
it("rejects a comparator that does not give a number", () =>
  expect(() => run('{@body const a=[1,2].sort((x,y)=>"a")}')).toThrow());
