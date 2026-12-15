## Module: interactive

Interactive visuals let the user explore: calculators, simulations, explainers with sliders, sortable tables and small tools.

### Structure

- Put the controls first and the results right under them, so the user sees the effect of each change.
- Keep state in one JavaScript object, and write one `render()` function that updates the page from it. Every control changes the state and calls `render()`.
- Run `render()` once at the start with sensible defaults, so the visual shows a useful result before the user acts.
- Update on `input` events, so results follow the user's hand.

### Controls

- Native elements already look like Onyx: `<input type="range">` is a thin neutral track with a round thumb, and number, date and select fields are filled. They work with the keyboard and screen readers.
- A `slider-row` lays out the muted label, the slider and the current value with its unit, right-aligned.
- Results are stat tiles: a `grid` of `tile` elements, each with a `label` and a `stat` value.
- A split or share reads well as one thin bar (8px, fully rounded) in two series colors, with a small legend of `swatch` keys under it.
- Format numbers for people: `toLocaleString()`, currency, percent and fixed decimals.

### Animation

- Use `requestAnimationFrame` for animation and simulations, with a Play/Pause button.
- When `matchMedia("(prefers-reduced-motion: reduce)").matches` is true, show the final state, or step on a click.

```html
<label class="slider-row"><span>Loan amount</span><input id="amount" type="range" min="50000" max="1000000" step="5000" value="400000"><output id="amountV"></output></label>
<label class="slider-row"><span>Interest rate</span><input id="rate" type="range" min="1" max="10" step="0.1" value="6"><output id="rateV"></output></label>
<label class="slider-row"><span>Term</span><input id="years" type="range" min="5" max="30" step="5" value="30"><output id="yearsV"></output></label>
<div class="grid" style="margin-top: 16px" aria-live="polite">
  <div class="tile"><span class="label">Monthly payment</span><span class="stat" id="pay"></span></div>
  <div class="tile"><span class="label">Total interest</span><span class="stat" id="interest"></span></div>
</div>
<script>
  const state = { amount: 400000, rate: 6, years: 30 };
  const money = (v) => v.toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 0 });
  const show = (id, text) => (document.getElementById(id).textContent = text);
  function render() {
    const r = state.rate / 100 / 12, n = state.years * 12;
    const pay = (state.amount * r) / (1 - Math.pow(1 + r, -n));
    show("amountV", money(state.amount));
    show("rateV", state.rate.toFixed(1) + "%");
    show("yearsV", state.years + " years");
    show("pay", money(pay));
    show("interest", money(pay * n - state.amount));
  }
  for (const key of Object.keys(state)) {
    document.getElementById(key).addEventListener("input", (e) => {
      state[key] = Number(e.target.value);
      render();
    });
  }
  render();
</script>
```
