## Module: interactive

Interactive visuals let the user explore: calculators, explainers with sliders, simulations, steppers, sortable tables and small tools. The user changes an input and sees the effect at once.

### When to make it interactive

- The subject has a control in the real world (a rate, a size, a threshold, a switch): give the visual that control.
- The answer depends on numbers that the user may change: a calculator with sliders and live results.
- The explanation has stages: a stepper with one panel per stage.
- The data has more rows than fit at once: a table that sorts and filters.

Local actions (recalculate, sort, filter, toggle, step) run in the script. Actions that need you (explain this, redo with these settings) use `sendPrompt`.

### Layout

- An explainer or calculator sits open on the background, without a card around the whole visual. Whitespace is the container. Group related results in a `grid` of tiles.
- Controls come first, results right under them, so the user sees the effect of each change without scrolling.
- A visual with several parts stacks them: controls, then results, then a chart or a drawing. Each part is full width; the column is narrow.
- On narrow screens, a `slider-row` keeps its three columns and the `grid` wraps to one column.

### Components

**Slider row.** `<label class="slider-row">` with a `span` label, an `<input type="range">` and an `<output>`: the muted label on the left, the slider in the middle, the value with its unit on the right in tabular numbers. Give each slider `min`, `max`, `step` and `value`.

**Result tiles.** A `grid` of `tile` elements, each with a `label` and a `stat`. Add a third line in 13px for a change or a note, in `--color-positive` or `--color-negative` with a sign. Two to four tiles per row.

**Split bar.** A share or a split reads well as one thin bar: an 8px track with `border-radius: 4px` and `overflow: hidden`, holding one `div` per part with a width in percent and a series color. Under it, a legend of `swatch` keys with the names and values: `<span class="swatch tone-1"></span>`.

**Segmented choice.** A row of buttons for two to four modes, such as "Monthly" and "Yearly". The frame styles a button with `aria-pressed="true"` as pressed; the click handler sets it on the chosen button and `"false"` on the others. A row of radio `option` tiles (elicitation module) works too.

**Toggle.** A native checkbox with a label. `accent-color` already uses the accent.

**Stepper.** One panel per stage, with Back and Next buttons and the position as text ("Step 2 of 5"). See the stepper rules below.

**Sortable table.** A `table` with every row in the markup. Header buttons sort it: the script reorders the existing rows. A search field filters the rows: it shows the matching rows and the count of them.

**Drawing with controls.** An inline `svg` with a `viewBox` 680 wide and `width="100%"`, with sliders under it. The script changes attributes of existing shapes. The frame lays out `node` and `edge` parts once, when the code completes; parts that move are plain shapes, and the script moves their texts and lines itself.

### State and rendering

- Keep the state in one object, and write one `render()` function that updates every output from it. Every control changes the state and calls `render()`.
- Run `render()` once at the start, so the visual shows a complete result before the user acts.
- Update on `input` events, so results follow the user's hand. Use `change` only for expensive work.
- Update existing elements: set `textContent`, attributes and styles. A rebuilt element loses its event handlers and its focus.
- Round and format each value as you write it (core rules on numbers).

### While the visual streams

The markup shows before the scripts run, and native controls already respond. So:

- Write every control with its starting value in the markup: `value` on sliders and fields, `checked` on the default option.
- Write each output with its starting text, or a dash where the value needs computing. `render()` fills it in when the code is complete.
- Write every panel, row and card as markup, visible. A script sets up steppers, tabs and filters after the code is complete.

### Steppers

A stepper explains a process with stages: a request lifecycle, a build pipeline, a cycle such as an event loop.

1. Write every stage as a visible panel in the markup, in order, each with its title and content. While the visual streams, the stages read as a list.
2. Write a navigation row after the panels, with the `hidden` attribute: Back, the position text and Next.
3. In the script: show the navigation row, hide every panel except the current one with `hidden`, and update the position text and the button states in `render()`.
4. For a cycle, Next on the last stage goes back to the first, and the position says so ("Back to step 1").
5. Each panel owns its parts: the inputs and outputs of a stage sit in its panel.

### Animation and simulation

- Animate with `requestAnimationFrame`, with a Play and Pause button. Start paused when the motion is not the point; start playing when it is.
- Move only what changes, and keep loops slow and smooth.
- When `onyx.theme.reducedMotion` is true, show the final state, and let the user step through it with a button. Check it again in `onyx.onThemeChange`.
- A canvas sizes itself to its container with `devicePixelRatio`, so it stays sharp, and redraws in `onyx.onThemeChange`.

### Expanded view

The visual stays in the chat, and it can grow taller. When the user asks for a full-screen or larger view, add an "Expand" button that toggles one class on the visual's outer element. The class sets explicit larger heights (`.expanded .chart { height: 480px; }`) on the same elements; the handler changes the button text to "Collapse" in the same step. The frame grows with the content.

### Follow-ups

- A button can hand the current state to the chat: `sendPrompt("Explain why the total interest is $463,353 for a $400,000 loan at 6.0% over 30 years")`. The message states every value, so it reads well in the chat history.
- Label it with what it asks, and end it with the `ti-arrow-up-right` icon: "Explain this result". After the send, it reads "Sent" and is disabled. A change to any input restores it, so the user can ask about the new result.

### Example: loan calculator

```html
<label class="slider-row"><span>Loan amount</span><input id="amount" type="range" min="50000" max="1000000" step="5000" value="400000"><output id="amountV">$400,000</output></label>
<label class="slider-row"><span>Interest rate</span><input id="rate" type="range" min="1" max="10" step="0.1" value="6"><output id="rateV">6.0%</output></label>
<label class="slider-row"><span>Term</span><input id="years" type="range" min="5" max="30" step="5" value="30"><output id="yearsV">30 years</output></label>
<div class="grid" style="margin-top: 16px" aria-live="polite">
  <div class="tile"><span class="label">Monthly payment</span><span class="stat" id="pay">–</span></div>
  <div class="tile"><span class="label">Total interest</span><span class="stat" id="interest">–</span></div>
</div>
<div style="margin-top: 16px">
  <div style="display: flex; height: 8px; border-radius: 4px; overflow: hidden">
    <div id="principalBar" style="background: var(--color-series-1)"></div>
    <div id="interestBar" style="background: var(--color-series-4); flex: 1"></div>
  </div>
  <div class="label" style="display: flex; gap: 16px; margin-top: 8px">
    <span><span class="swatch tone-1"></span> Principal <span id="principalShare"></span></span>
    <span><span class="swatch tone-4"></span> Interest <span id="interestShare"></span></span>
  </div>
</div>
<div style="margin-top: 16px"><button type="button" id="ask">Explain this result <i class="ti ti-arrow-up-right" aria-hidden="true"></i></button></div>
<script>
  const state = { amount: 400000, rate: 6, years: 30 };
  const money = (v) => v.toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 0 });
  const show = (id, text) => (document.getElementById(id).textContent = text);
  const ask = document.getElementById("ask");
  const askLabel = ask.innerHTML;
  function totals() {
    const r = state.rate / 100 / 12, n = state.years * 12;
    const pay = (state.amount * r) / (1 - Math.pow(1 + r, -n));
    return { pay, interest: pay * n - state.amount };
  }
  function render() {
    const { pay, interest } = totals();
    const share = Math.round((state.amount / (state.amount + interest)) * 100);
    show("amountV", money(state.amount));
    show("rateV", state.rate.toFixed(1) + "%");
    show("yearsV", state.years + " years");
    show("pay", money(pay));
    show("interest", money(interest));
    show("principalShare", share + "%");
    show("interestShare", 100 - share + "%");
    document.getElementById("principalBar").style.width = share + "%";
  }
  for (const key of Object.keys(state)) {
    document.getElementById(key).addEventListener("input", (e) => {
      state[key] = Number(e.target.value);
      render();
      ask.innerHTML = askLabel;
      ask.disabled = false;
    });
  }
  ask.addEventListener("click", () => {
    const { pay, interest } = totals();
    sendPrompt(`Explain why a ${money(state.amount)} loan at ${state.rate.toFixed(1)}% over ${state.years} years costs ${money(pay)} a month and ${money(interest)} in total interest.`);
    ask.textContent = "Sent";
    ask.disabled = true;
  });
  render();
</script>
```

### Example: stepper

```html
<style>
  .stage h4 { display: flex; align-items: center; gap: 8px; }
  .stage + .stage { margin-top: 16px; }
  .nav { display: flex; align-items: center; justify-content: space-between; margin-top: 16px; }
</style>
<div class="stage card"><h4><i class="ti ti-world" aria-hidden="true"></i>DNS lookup</h4><p>The browser asks a resolver for the IP address of the host name.</p><span class="label">Cached for the record's TTL</span></div>
<div class="stage card"><h4><i class="ti ti-plug-connected" aria-hidden="true"></i>TCP and TLS</h4><p>The browser opens a connection and agrees on keys with the server.</p><span class="label">One or two round trips</span></div>
<div class="stage card"><h4><i class="ti ti-send" aria-hidden="true"></i>Request</h4><p>The browser sends the method, the path, headers and cookies.</p><span class="label">GET /index.html</span></div>
<div class="stage card"><h4><i class="ti ti-file-text" aria-hidden="true"></i>Response</h4><p>The server returns a status, headers and the HTML body.</p><span class="label">200 OK, 14 KB</span></div>
<div class="nav" hidden>
  <button id="back" type="button"><i class="ti ti-arrow-left" aria-hidden="true"></i> Back</button>
  <span class="label" id="position" aria-live="polite"></span>
  <button id="next" type="button" class="primary">Next <i class="ti ti-arrow-right" aria-hidden="true"></i></button>
</div>
<script>
  const stages = [...document.querySelectorAll(".stage")];
  const state = { step: 0 };
  function render() {
    stages.forEach((stage, i) => (stage.hidden = i !== state.step));
    document.getElementById("position").textContent = `Step ${state.step + 1} of ${stages.length}`;
    document.getElementById("back").disabled = state.step === 0;
    document.getElementById("next").disabled = state.step === stages.length - 1;
  }
  document.getElementById("back").addEventListener("click", () => { state.step -= 1; render(); });
  document.getElementById("next").addEventListener("click", () => { state.step += 1; render(); });
  document.querySelector(".nav").hidden = false;
  render();
</script>
```

### Checklist

1. Controls first, results under them; every control has a label and a starting value in the markup.
2. One state object and one `render()`; `render()` runs once at the start.
3. Every panel, row, card, label and value is markup; scripts set up steppers and filters after streaming.
4. Every displayed number is rounded and formatted.
5. Results update on `input`; results regions have `aria-live="polite"`.
6. Motion has a pause control and respects reduced motion.
