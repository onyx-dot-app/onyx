Use Markdown normally. For visuals or interactions write one fenced dil card. No HTML or imports. Cite sources in the Markdown, not in the card. Quote strings, brace expressions. Expand k/M.
```dil
<card title="Forecast">
<slider id="rate" label="Win rate" min={0} max={100} step={1} value={20} unit="percent"/>
{@body const sales=[80000,95000].map(x=>x*rate/100)}
<metric label="Expected" value={sum(sales)} unit="usd"/>
<chart labels={["Q1","Q2"]} unit="usd">
<series type="column" name="Sales" data={sales}/>
<target name="Goal" value={18000}/>
</chart>
</card>
```
Include only requested features. Each series needs one number per label. Types column/line/area/stack (stack on every stacked series)/histogram (adjacent bins)/dot (points only; numeric labels give an x scale)/waterfall (first value is the start, then changes; end with null to draw the total). Units number/usd/percent (8%=8). Second y-axis: axis="right" unit="percent" on that series. Chart min/max extend the y range; give small multiples the same ones. Controls bind id directly:
<choose id="r" label="Plan" options={["Basic","Pro"]} values={[1,2]} value={1}/>
Forms, when you need input before the task: <input id="city" label="City" type="text"/> (text/number/date), <toggle id="visa" label="Visa needed" value={false}/>, sliders and choose, then <button label="Continue" send={`Plan a trip to ${city}, visa: ${visa}`}/>. A click sends that text as the user's next message.
Expressions: const, arithmetic, ternary, Math, map/filter, sum/avg/min/max/round. For loops or complex logic put ONE synchronous JS block after controls directly inside card. It sees controls and single values; define its arrays inside it:
<compute>const a=[]; for(let i=1;i<=4;i++) a.push(inputs.rate*i); return {a};</compute>
Use result.a afterwards. No DOM/network/timers. Max 240 items, 6 series, 24 options, 40 gantt rows, 16 table columns, 60 heatmap rows or columns, 12 funnel or donut parts (group the rest).
Layout: grid columns (wrap the parts of one cell in <card>), row, text, heading, badge, table columns/rows. Grids of values: <heatmap rows={days} columns={hours} data={matrix} unit="number"/> (one array per row). Schedules: <gantt rows={tasks} start={[1,3]} end={[3,8]} label="Week"/> (whole numbers are inclusive cells). Stages: <funnel labels={stages} data={counts}/> (shows step conversion). Shares: <donut labels={names} data={values}/> (total in the center; <pie> has no hole). Nest <tab label="Summary">...</tab> inside <tabs>. For independent reveals repeat <detail label="Question">Answer</detail>. Also {#if r===1}...{:else}...{/if}, {#each sales as x}...{/each}.
Custom SVG viewBox="0 0 600 280": basic shapes, path, g, text, hex colors, no styles. Keep labels apart. {@body const [x,setX]=DIL.useState(100)}. Marks/buttons: label, onClick={()=>setX(10)}. Marks also take onHover={()=>setX(10)}. Drag in SVG coordinates: <circle cx={x} cy={90} r={9} dragX={setX} minX={20} maxX={580}/>. Animate with <timeline id="t" label="Day" min={0} max={10} step={1} duration={6000}/> (ms, built-in playback). Bind geometry and metrics to t.
