import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import { WidgetSendContext } from "@/lib/widgets/sendContext";
import { AnswerMarkdown } from "../components";

const show = (dil: string) =>
  render(<AnswerMarkdown content={"~~~dil\n" + dil + "\n~~~"} />);

const start = `~~~dil
<card title="Forecast">
{@body const [rate,setRate]=DIL.useState(20)}
{@body const regions=[{name:"East",sales:800},{name:"West",sales:200}]}
<slider label="Win rate" min={0} max={100} step={5} value={rate} onChange={setRate} unit="percent" />
<grid columns={2}>
{#each regions as region}
<metric label={region.name} value={region.sales*rate/100} unit="usd" />
{/each}
</grid>
`;
const end = `{#if rate > 20}<text>Above plan</text>{:else}<text>On plan</text>{/if}
<button onClick={()=>setRate(20)}>Restore</button>
</card>
~~~`;

test("preserves a live scenario through partial tags, conditional changes and a late footnote", async () => {
  const { rerender } = render(
    <AnswerMarkdown streaming content={start + "<tex"} />
  );
  const slider = await screen.findByRole("slider", { name: "Win rate" });
  expect(screen.getByText("$160")).toBeVisible();
  fireEvent.keyDown(slider, { key: "ArrowRight" });
  expect(screen.getByText("$200")).toBeVisible();
  rerender(<AnswerMarkdown streaming content={start + end} />);
  expect(screen.getByRole("slider")).toBe(slider);
  expect(screen.getByText("Above plan")).toBeVisible();
  rerender(
    <AnswerMarkdown
      content={start + end + "\n\nResult[^1]\n\n[^1]: Estimate"}
    />
  );
  expect(screen.getByText("$200")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Restore" }));
  expect(screen.getByText("On plan")).toBeVisible();
});

test("restores the last working scenario when a denominator becomes zero", async () => {
  show(`<card title="Price">
<slider id="quantity" label="Quantity" min={0} max={20} step={1} value={1} />
<metric label="Per item" unit="usd" value={75/quantity} />
</card>`);
  const slider = await screen.findByRole("slider", { name: "Quantity" });
  fireEvent.keyDown(slider, { key: "ArrowLeft" });
  expect(screen.queryByText("$75")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /reset/i }));
  expect(screen.getByText("$75")).toBeVisible();
});

test("a tab and its chart switch together, with isolated local series bindings", async () => {
  show(`<card title="Quarterly">
<tabs>
<tab label="Sales"><chart labels={["Q1","Q2"]} unit="usd"><series name="Sales" type="bar" data={[8000,9000]} /></chart><metric label="Sales total" unit="usd" value={s1_total}/></tab>
<tab label="Staff"><chart labels={["Q1","Q2"]} unit="number"><series name="Staff" type="line" data={[10,12]} /></chart><metric label="Employees" value={s1_last}/></tab>
</tabs>
</card>`);
  expect(await screen.findByText("$17,000")).toBeVisible();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "Staff" }), {
    button: 0,
  });
  expect(screen.getByText("12", { selector: ".dil-metric div" })).toBeVisible();
  expect(screen.queryByText("$17,000")).toBeNull();
});

test("a failed visual keeps its source collapsed and never runs code", async () => {
  const { rerender } = render(<AnswerMarkdown content={start} />);
  expect(
    await screen.findByText(/This visual could not be shown/)
  ).toBeVisible();
  expect(screen.queryByRole("slider")).toBeNull();
  rerender(
    <AnswerMarkdown
      content={
        '~~~dil\n<card title="X"><text>{window.location.href}</text></card>\n~~~'
      }
    />
  );
  expect(screen.queryByText(/window.location.href/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show formulas" }));
  expect(screen.getByText(/window.location.href/)).toBeVisible();
});

test("links keyboard and pointer actions in a custom diagram to dashboard state", async () => {
  show(`<card title="Regions">
{@body const [chosen,setChosen]=DIL.useState(0)}
<svg viewBox="0 0 400 140" label="Coverage">
{#each ["East","West"] as region,i}
<g transform={\`translate(\${i*160},0)\`} label={region} onClick={()=>setChosen(i)}>
<circle cx={70} cy={70} r={40+10*Math.cos(Math.PI*i)} fill={chosen===i?"blue":"purple"} />
<text x="70" y="70" textAnchor="middle">{region}</text>
</g>
{/each}
</svg>
<metric label="Orders" value={[410,350][chosen]} />
</card>`);
  const west = await screen.findByRole("button", { name: "West" });
  expect(west).toHaveAttribute("transform", "translate(160,0)");
  expect(west.querySelector("circle")).toHaveAttribute("r", "30");
  fireEvent.keyDown(west, { key: "Enter" });
  expect(screen.getByText("350")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "East" }));
  expect(screen.getByText("410")).toBeVisible();
});

test("hover previews, click commits, and a keyboard handle updates the same state", async () => {
  show(`<card title="Explore">
{@body const [x,setX]=DIL.useState(20)}
{@body const [y,setY]=DIL.useState(10)}
<svg viewBox="0 0 200 80">
<g label="Review" onHover={()=>setY(22)} onClick={()=>{setX(35);setY(15)}}><rect width={80} height={20}/></g>
<circle label="Quantity" cx={x} cy={y} r={8} dragX={setX} minX={0} maxX={100}/>
</svg>
<text>{x} / {y}</text>
</card>`);
  const mark = await screen.findByRole("button", { name: "Review" });
  fireEvent.pointerEnter(mark);
  expect(screen.getByText("20 / 22")).toBeVisible();
  fireEvent.pointerLeave(mark);
  expect(screen.getByText("20 / 10")).toBeVisible();
  fireEvent.click(mark);
  const handle = screen.getByRole("slider", { name: "Quantity" });
  fireEvent.keyDown(handle, { key: "ArrowRight" });
  expect(screen.getByText("36 / 15")).toBeVisible();
  fireEvent.keyDown(handle, { key: "End" });
  expect(screen.getByText("100 / 15")).toBeVisible();
});

test("a timeline supports scrubbing, replay and jumping to a state", async () => {
  show(`<card title="Journey">
<text>Week {t}</text>
<timeline id="t" label="Time" min={0} max={12} step={1} duration={1200}/>
<button onClick={()=>setT(12)}>Finish</button>
{#if t<5}<text>Preparing</text>{:else if t<12}<text>Moving</text>{:else}<text>Complete</text>{/if}
</card>`);
  const slider = await screen.findByRole("slider", { name: "Time" });
  fireEvent.keyDown(slider, { key: "ArrowRight" });
  expect(screen.getByText("Week 1")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Play" }));
  expect(screen.getByRole("button", { name: "Pause" })).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Finish" }));
  expect(screen.getByText("Complete")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Play" }));
  expect(screen.getByText("Week 0")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Pause" }));
});

test("playback advances by elapsed time, skips late frames and stops at the end", async () => {
  show(
    `<card title="Time"><timeline id="t" label="Day" min={0} max={10} step={0.1} duration={1000}/><text>Day {t}</text></card>`
  );
  const play = await screen.findByRole("button", { name: "Play" });
  const frames: FrameRequestCallback[] = [];
  const clock = jest.spyOn(performance, "now").mockReturnValue(0);
  const schedule = jest
    .spyOn(window, "requestAnimationFrame")
    .mockImplementation((frame) => frames.push(frame));
  const cancel = jest
    .spyOn(window, "cancelAnimationFrame")
    .mockImplementation(() => {
      frames.length = 0;
    });
  try {
    fireEvent.click(play);
    act(() => frames.shift()?.(500));
    expect(screen.getByText("Day 5")).toBeVisible();
    fireEvent(document, new Event("visibilitychange"));
    expect(frames).toHaveLength(0);
    expect(screen.getByText("Day 5")).toBeVisible();
    fireEvent.click(play);
    act(() => frames.shift()?.(550));
    expect(screen.getByText("Day 10")).toBeVisible();
    expect(screen.getByRole("button", { name: "Play" })).toBeVisible();
  } finally {
    schedule.mockRestore();
    cancel.mockRestore();
    clock.mockRestore();
  }
});

test("groups consecutive dashboard metrics without overriding explicit grids", async () => {
  show(`<card title="Pipeline">
<metric label="Signed" value={5}/><metric label="Proposed" value={9}/>
<grid columns={1}><metric label="Total" value={14}/></grid>
</card>`);
  const signed = await screen.findByText("Signed");
  expect(signed.closest(".dil-metrics")).toContainElement(
    screen.getByText("Proposed")
  );
  expect(screen.getByText("Total").closest(".dil-metrics")).toBeNull();
});

it.each(["line", "column"])("centers the only %s chart label", async (kind) => {
  const { container } = show(
    `<card title="Sales"><chart labels={["July"]}><series type="${kind}" name="Sales" data={[8]}/></chart></card>`
  );
  await screen.findByRole("slider");
  const label = container.querySelector("svg text[x][text-anchor=middle]");
  expect(label?.textContent).toBe("July");
  expect(Number(label?.getAttribute("x"))).toBeGreaterThan(200);
});

it("retains independently valid metrics if a chart has incomplete data", async () => {
  show(
    `<card title="Revenue"><metric label="Sales" value={400} unit="usd"/><chart labels={["A","B"]}><series type="line" name="Sales" data={[400]}/></chart></card>`
  );
  expect(await screen.findByText("$400")).toBeVisible();
  expect(screen.getByText(/This visual could not be shown/)).toBeVisible();
  expect(screen.queryByRole("slider")).toBeNull();
});
it("renders independent expandable panels in a named tab", async () => {
  show(
    `<card title="Prep"><tabs><tab title="Checklist"><expandable title="Stock">Count it</expandable><expandable title="Cost">Check it</expandable></tab><tab title="Notes"><text>Done</text></tab></tabs></card>`
  );
  fireEvent.click(await screen.findByRole("button", { name: /Stock/ }));
  fireEvent.click(screen.getByRole("button", { name: /Cost/ }));
  expect(screen.getByText("Count it")).toBeVisible();
  expect(screen.getByText("Check it")).toBeVisible();
});

it("accepts a top-level tab set and safe inline emphasis", async () => {
  show(
    `<tabs><tab label="Sales"><text>Sales <strong>rose</strong></text></tab><tab label="Costs"><text>Costs fell</text></tab></tabs>`
  );
  expect(await screen.findByText("rose")).toBeVisible();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "Costs" }), {
    button: 0,
  });
  expect(await screen.findByText("Costs fell")).toBeVisible();
  expect(screen.queryByText("rose")).toBeNull();
});

it("keeps nested badges and facts visible inside tab prose", async () => {
  show(
    `<card title="Briefing"><tabs><tab label="First"><text>Alerts<badge value="Critical"/><detail label="Source" value="External"/></text></tab><tab label="Second"><text>Next</text></tab></tabs></card>`
  );
  expect(await screen.findByText("Critical")).toBeVisible();
  expect(screen.getByText("External")).toBeVisible();
});

function pickTab(name: string) {
  fireEvent.mouseDown(screen.getByRole("tab", { name }), { button: 0 });
}

it("keeps same-named selectors independent across panels, including a titleless card", async () => {
  show(`<card><tabs>
<tab label="Pipeline"><choose id="region" label="Region" options={["West","East"]}/><metric label="Owner" value={region}/></tab>
<tab label="Customers"><choose id="region" label="Region" options={["US","UK"]}/><metric label="Owner" value={region}/></tab>
</tabs></card>`);
  await screen.findByRole("tab", { name: "Pipeline" });
  pickTab("East");
  pickTab("Customers");
  expect(screen.getByRole("tab", { name: "US" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  pickTab("UK");
  pickTab("Pipeline");
  expect(screen.getByRole("tab", { name: "East" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  expect(
    screen.getByText("East", { selector: ".dil-metric div" })
  ).toBeVisible();
});
it("keeps a tab group beside the summary and honors the default panel", async () => {
  show(`<card title="Quarter"><heading>Overview</heading>
<tabs defaultValue="costs"><tab id="sales" label="Sales"><text>Higher revenue</text></tab><tab id="costs" label="Costs"><text>Lower spend</text></tab></tabs></card>`);
  expect(await screen.findByText("Lower spend")).toBeVisible();
  pickTab("Sales");
  expect(screen.getByText("Higher revenue")).toBeVisible();
  expect(screen.queryByText("Lower spend")).toBeNull();
});
it("maps labeled options to typed values and updates the total", async () => {
  show(
    `<card title="Invoice"><select id="units" label="Pack" options={[{label:"Basic",value:2},{label:"Pro",value:5}]} defaultValue="Basic"/><metric label="Total" unit="usd" value={units*10}/></card>`
  );
  expect(await screen.findByText("$20")).toBeVisible();
  pickTab("Pro");
  expect(screen.getByText("$50")).toBeVisible();
});
it("keeps long choices in an Opal dropdown", async () => {
  show(
    `<card title="Report"><choose id="area" label="Office" options={["North","South","East","West","Central"]}/><text>{area}</text></card>`
  );
  const trigger = await screen.findByRole("combobox", { name: "Office" });
  fireEvent.click(trigger);
  fireEvent.click(await screen.findByRole("option", { name: "Central" }));
  expect(screen.getByText("Central", { selector: "p" })).toBeVisible();
});

it("renders list and paragraph content inside model-generated tabs", async () => {
  show(`<tabs><tab label="Detection"><list><item>Login alerts</item></list></tab>
<tab label="Containment"><h3>Next steps</h3><p>Verify isolation</p></tab></tabs>`);
  expect(await screen.findByRole("listitem")).toHaveTextContent("Login alerts");
  pickTab("Containment");
  expect(screen.getByText("Verify isolation")).toBeVisible();
});
it("accepts column and cell markup within a panel", async () => {
  show(`<tabs><tab label="Q1"><table><column label="Bookings"/><row><cell>12</cell></row></table></tab>
<tab label="Q2"><text>Pending</text></tab></tabs>`);
  expect(await screen.findByRole("columnheader")).toHaveTextContent("Bookings");
  expect(screen.getByRole("cell")).toHaveTextContent("12");
});

it("draws histogram bins with no gaps between them", async () => {
  const { container } = show(
    `<card title="Latency"><chart labels={["0-10","10-20","20-30"]}><series type="histogram" name="Requests" data={[2,6,4]}/></chart></card>`
  );
  await screen.findByRole("slider");
  const bars = [...container.querySelectorAll("svg g[opacity] rect")].map(
    (r) => ({
      x: Number(r.getAttribute("x")),
      width: Number(r.getAttribute("width")),
    })
  );
  expect(bars).toHaveLength(3);
  bars.slice(1).forEach((bar, i) => {
    const prev = bars[i] ?? bar;
    expect(bar.x - (prev.x + prev.width)).toBeLessThan(1.01);
  });
});

it("plots a percent series on its own right axis", async () => {
  const { container } =
    show(`<card title="Revenue and margin"><chart labels={["Jan","Feb","Mar","Apr"]} unit="usd">
<series type="column" name="Revenue" data={[120000,135000,150000,160000]}/>
<series type="line" name="Margin" axis="right" unit="percent" data={[38,41,40,44]}/>
</chart></card>`);
  await screen.findByRole("slider");
  expect(screen.getByText("44%")).toBeInTheDocument();
  const points = [
    ...container.querySelectorAll('circle[stroke="var(--theme-purple-05)"]'),
  ].map((c) => Number(c.getAttribute("cy")));
  expect(points).toHaveLength(4);
  expect(Math.max(...points) - Math.min(...points)).toBeGreaterThan(100);
});

it("renders a computed 7 by 24 heatmap as one part", async () => {
  const { container } = show(`<card title="Tickets">
{@body const days=["Mon","Tue","Wed","Thu","Fri","Sat","Sun"]}
{@body const hours=[0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23]}
{@body const m=days.map((d,i)=>hours.map(h=>Math.max(0,(h>=9&&h<=17?20:4)+(i===0?6:0)-(i>=5?10:0))))}
<heatmap rows={days} columns={hours} data={m} unit="number"/>
</card>`);
  expect(await screen.findByRole("img", { name: "Tickets" })).toBeVisible();
  expect(container.querySelectorAll(".dil-heatmap rect title")).toHaveLength(
    168
  );
  expect(
    [...container.querySelectorAll(".dil-heatmap rect title")].map(
      (x) => x.textContent
    )
  ).toContain("Mon · 9: 26");
  expect(screen.queryByText(/This visual could not be shown/)).toBeNull();
});

it("shows the fallback for a heatmap whose rows do not match its data", async () => {
  show(
    `<card title="Grid"><heatmap rows={["A","B"]} columns={["x","y"]} data={[[1,2]]}/></card>`
  );
  expect(
    await screen.findByText(/This visual could not be shown/)
  ).toBeVisible();
});

it("places dots on a numeric x scale with no connecting line", async () => {
  const { container } = show(
    `<card title="Spend"><chart labels={[1,2,10]}><series type="scatter" name="Signups" data={[12,15,30]}/></chart></card>`
  );
  await screen.findByRole("slider");
  const dots = [...container.querySelectorAll("svg circle")].map((c) =>
    Number(c.getAttribute("cx"))
  );
  expect(dots).toHaveLength(3);
  const [a = 0, b = 0, c = 0] = dots;
  expect((c - b) / (b - a)).toBeCloseTo(8, 0);
  expect(container.querySelector('path[fill="none"]')).toBeNull();
});

it.each(["[120,45,-30,null]", "[50,12,-8,54]"])(
  "floats waterfall steps, colors ups and downs and ends on the total %s",
  async (data) => {
    const { container } = show(
      `<card title="Cash"><chart labels={["Start","Revenue","Payroll","End"]} unit="usd"><series type="waterfall" name="Cash" data={${data}}/></chart></card>`
    );
    await screen.findByRole("slider");
    const bars = [...container.querySelectorAll("svg g[opacity] rect")];
    const [start, up, , end] = bars;
    expect(bars.map((r) => r.getAttribute("fill"))).toEqual([
      null,
      "var(--theme-green-05)",
      "var(--status-error-05)",
      null,
    ]);
    const bottom = (r?: Element) =>
      Number(r?.getAttribute("y")) + Number(r?.getAttribute("height"));
    expect(bottom(up)).toBeLessThan(bottom(start));
    expect(bottom(end)).toBeCloseTo(bottom(start));
  }
);

it("shares a fixed y range across small charts", async () => {
  const { container } = show(`<card title="Orders"><grid columns={2}>
<chart labels={["W1","W2"]} min={0} max={40}><series type="line" name="North" data={[20,35]}/></chart>
<chart labels={["W1","W2"]} min={0} max={40}><series type="line" name="West" data={[30,30]}/></chart>
</grid></card>`);
  await screen.findAllByRole("slider");
  const tops = [...container.querySelectorAll("svg[role=slider]")].map(
    (svg) => svg.querySelectorAll("text")[0]?.textContent
  );
  expect(tops[0]).toBe(tops[1]);
});

it("draws gantt bars over inclusive whole-number cells", async () => {
  const { container } = show(
    `<card title="Plan"><gantt rows={["Design","Build"]} start={[1,3]} end={[3,8]} label="Week"/></card>`
  );
  expect(await screen.findByRole("img", { name: "Plan" })).toBeVisible();
  const [design, build] = [...container.querySelectorAll(".dil-gantt rect")];
  const width = (r?: Element) => Number(r?.getAttribute("width"));
  expect(width(build) / width(design)).toBeCloseTo(2, 1);
  expect(
    [...container.querySelectorAll(".dil-gantt title")].map(
      (t) => t.textContent
    )
  ).toEqual(["Design: 1–3", "Build: 3–8"]);
});

it("labels each funnel stage with its conversion from the previous stage", async () => {
  show(
    `<card title="Funnel"><funnel labels={["Visits","Signups","Paid"]} data={[10000,2500,1000]}/></card>`
  );
  expect(await screen.findByRole("img", { name: "Funnel" })).toBeVisible();
  expect(screen.getByText("25% of previous")).toBeInTheDocument();
  expect(screen.getByText("40% of previous")).toBeInTheDocument();
});

it.each([
  [
    `<donut labels={["NYC","London","Berlin","Remote"]} data={[45,30,15,10]}/>`,
    4,
    "45%",
  ],
  [
    `<chart labels={["Chat","Email"]}><series type="pie" name="Share" data={[3,1]}/></chart>`,
    2,
    "75%",
  ],
])(
  "draws a donut with a share for each slice %#",
  async (part, slices, share) => {
    const { container } = show(`<card title="Mix">${part}</card>`);
    expect(await screen.findByRole("img", { name: "Mix" })).toBeVisible();
    expect(container.querySelectorAll(".dil-donut path")).toHaveLength(slices);
    expect(screen.getByText(share)).toBeInTheDocument();
    expect(screen.queryByRole("slider")).toBeNull();
  }
);

it.each([
  [`<donut labels={["All"]} data={[5]}/>`, "none"],
  [`<pie labels={["All","None"]} data={[5,0]}/>`, "var(--theme-blue-05)"],
])("draws a slice of the whole ring as a circle %#", async (part, fill) => {
  const { container } = show(`<card title="Whole">${part}</card>`);
  expect(await screen.findByRole("img", { name: "Whole" })).toBeVisible();
  expect(container.querySelector(".dil-donut circle")).toHaveAttribute(
    "fill",
    fill
  );
});

it("draws a pie with a large slice as a filled wedge", async () => {
  const { container } = show(
    `<card title="Split"><pie labels={["A","B"]} data={[3,1]}/></card>`
  );
  await screen.findByRole("img", { name: "Split" });
  const [large] = [...container.querySelectorAll(".dil-donut path")];
  expect(large?.getAttribute("d")).toMatch(/A\S+ \S+ 0 1 1 .* Z$/);
});

it("spaces gantt ticks evenly for fractional times", async () => {
  const { container } = show(
    `<card title="Plan"><gantt rows={["A","B"]} start={[0.5,1.5]} end={[2.5,4]}/></card>`
  );
  await screen.findByRole("img", { name: "Plan" });
  expect(container.querySelectorAll(".dil-gantt rect")).toHaveLength(2);
  expect(screen.getByText("0.5")).toBeInTheDocument();
  expect(screen.getByText("4")).toBeInTheDocument();
});

const tripForm = `<card title="Trip">
<input id="city" label="City" type="text"/>
<toggle id="visa" label="Visa needed" value={false}/>
<button label="Continue" send={"Plan a trip to "+city+", visa: "+visa}/>
</card>`;

it("sends a form's answers as the user's message, and says when it did not", async () => {
  const send = jest.fn(async () => false);
  render(
    <WidgetSendContext.Provider value={send}>
      <AnswerMarkdown content={"~~~dil\n" + tripForm + "\n~~~"} />
    </WidgetSendContext.Provider>
  );
  fireEvent.change(await screen.findByRole("textbox", { name: "City" }), {
    target: { value: "Rome\u200b" },
  });
  fireEvent.click(screen.getByRole("switch", { name: "Visa needed" }));
  await act(async () =>
    fireEvent.click(screen.getByRole("button", { name: "Continue" }))
  );
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith("Plan a trip to Rome, visa: true");
  expect(screen.getByText("Could not send the visual's message")).toBeVisible();
});

it("does not send from a chat with no composer", async () => {
  show(tripForm);
  expect(
    await screen.findByRole("button", { name: "Continue" })
  ).toHaveAttribute("aria-disabled", "true");
});

it("does not send while the model writes the card", async () => {
  const send = jest.fn(async () => true);
  render(
    <WidgetSendContext.Provider value={send}>
      <AnswerMarkdown
        streaming
        content={"~~~dil\n" + tripForm.replace("</card>", "<text>")}
      />
    </WidgetSendContext.Provider>
  );
  fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
  expect(send).not.toHaveBeenCalled();
});

it("shows number and date fields", async () => {
  show(`<card title="Booking">
<input id="people" label="People" type="number" value={2} min={1} max={9}/>
<input id="day" label="Day" type="date" value="2027-01-05"/>
<metric label="Seats" value={people*2}/><text>{day}</text></card>`);
  expect(await screen.findByText("2027-01-05")).toBeVisible();
  const people = screen.getByRole("group", { name: "People" });
  const field = people.querySelector("input");
  if (!field) throw Error("No field");
  fireEvent.change(field, { target: { value: "6" } });
  expect(screen.getByText("12")).toBeVisible();
});

it("draws a tspan inside its text", async () => {
  show(
    `<card title="Login"><svg viewBox="0 0 200 40"><text x="5" y="20">No account? <tspan fill="#4f46e5">Sign up</tspan></text></svg></card>`
  );
  const link = await screen.findByText("Sign up");
  expect(link.tagName).toBe("tspan");
  expect(link.parentElement).toHaveTextContent("No account? Sign up");
});

test("a donut draws no slice for a zero value and keeps it in the key", async () => {
  show(
    `<card title="T"><donut label="Share" labels={["All","None"]} data={[5,0]}/></card>`
  );
  const ring = await screen.findByRole("img", { name: "Share" });
  expect(ring.querySelectorAll("path, circle")).toHaveLength(1);
  expect(screen.getByText("None")).toBeVisible();
});

test("a long whole-number schedule includes its last day and has few labels", async () => {
  show(
    `<card title="T"><gantt title="Plan" rows={["All","One"]} start={[1,1]} end={[130,1]}/></card>`
  );
  const plan = await screen.findByRole("img", { name: "Plan" });
  const [all, one] = [...plan.querySelectorAll("rect")].map((x) =>
    Number(x.getAttribute("width"))
  );
  const lines = [...plan.querySelectorAll("line")];
  expect(lines.length).toBeLessThan(20);
  const left = Number(lines[0]!.getAttribute("x1"));
  expect(left + all!).toBeCloseTo(592);
  expect(one).toBeCloseTo(all! / 130);
});

test("a cleared number field gets its value back, so the card and the message agree", async () => {
  show(
    `<card title="T"><input id="n" label="Seats" type="number" value={4}/><text>{n} seats</text></card>`
  );
  const field = await screen.findByRole("textbox");
  fireEvent.change(field, { target: { value: "" } });
  fireEvent.blur(field);
  expect(field).toHaveValue("4");
  expect(screen.getByText("4 seats")).toBeVisible();
});

test("a number field takes decimals and negative numbers", async () => {
  show(
    `<card title="T"><input id="n" label="Rate" type="number" value={1.5}/><text>{n*2} double</text></card>`
  );
  const field = await screen.findByRole("textbox");
  fireEvent.change(field, { target: { value: "-2.25" } });
  fireEvent.blur(field);
  expect(screen.getByText("-4.5 double")).toBeVisible();
});

test("the label of a number field names its input", async () => {
  show(
    `<card title="T"><input id="n" label="Seats" type="number" value={4}/></card>`
  );
  expect(await screen.findByRole("textbox", { name: "Seats" })).toHaveValue(
    "4"
  );
});

test("a value shows the unit that the card gives it", async () => {
  show(
    `<card title="T"><metric label="Delay" value={12.345} unit="ms"/><metric label="Runs" value={3}/></card>`
  );
  expect(await screen.findByText("12.35 ms")).toBeVisible();
  expect(screen.getByText("3")).toBeVisible();
});

test("a cut label of a funnel has its full text", async () => {
  show(
    `<card title="T"><funnel labels={["Enterprise trial signup","Paid"]} data={[9,3]}/></card>`
  );
  const title = await screen.findByText("Enterprise trial signup", {
    selector: "title",
  });
  expect(title.parentElement).toHaveTextContent("Enterprise tria…");
});

test("find in chat skips the source of a card that failed", async () => {
  show(`<card title="T"><metric value={missing}/></card>`);
  const notice = await screen.findByText(/This visual could not be shown/);
  expect(notice.closest("[data-chat-find-ignore]")).not.toBeNull();
});

test.each(["DIL", 'dil title="Plan"'])("a %s fence is a card", async (info) => {
  render(
    <AnswerMarkdown
      content={
        "~~~" + info + '\n<card title="Plan"><metric value={7}/></card>\n~~~'
      }
    />
  );
  expect(await screen.findByRole("group", { name: "Plan" })).toBeVisible();
});

test("a funnel of fractions shows their proportions", async () => {
  show(
    `<card title="T"><funnel label="Rates" labels={["Visits","Paid"]} data={[0.5,0.1]}/></card>`
  );
  const funnel = await screen.findByRole("img", { name: "Rates" });
  const [all, paid] = [...funnel.querySelectorAll("rect")].map((x) =>
    Number(x.getAttribute("width"))
  );
  expect(all! / paid!).toBeCloseTo(5);
});

test("an empty stage of a funnel has no bar, and a progress bar has its name", async () => {
  show(
    `<card title="T"><funnel label="Steps" labels={["All","Few","None"]} data={[1000,1,0]}/><progress label="Budget used" value={40}/></card>`
  );
  const funnel = await screen.findByRole("img", { name: "Steps" });
  const widths = [...funnel.querySelectorAll("rect")].map((x) =>
    Number(x.getAttribute("width"))
  );
  expect(widths.slice(1)).toEqual([1, 0]);
  expect(
    screen.getByRole("progressbar", { name: "Budget used" })
  ).toBeVisible();
});
