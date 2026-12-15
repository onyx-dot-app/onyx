## Module: interactive

Interactive visuals let the user explore: calculators, simulations, explainers with sliders, sortable tables and small tools.

### Structure

- Put the controls first and the results right under them, so the user sees the effect of each change.
- Keep state in one JavaScript object, and write one `render()` function that updates the page from it. Every control changes the state and calls `render()`.
- Run `render()` once at the start with sensible defaults, so the visual shows a useful result before the user acts.
- Update on `input` events, so results follow the user's hand.

### Controls

- Native elements already look like Onyx: `<input type="range">` is a thin track with an accent thumb, and number, date and select fields have a 1px border. They work with the keyboard and screen readers.
- Lay out a slider row as a three-column grid: the label on the left, the slider, and the current value with its unit on the right, in `--color-text` at weight 500.
- Show results as stat tiles: a `grid` of tiles with a `--color-surface` fill, the `--radius` corner, a `label` and a `stat` value.
- A split or share reads well as one thin bar (8px, fully rounded) in two series colors, with a small legend under it.
- Format numbers for people: `toLocaleString()`, currency, percent and fixed decimals.

### Animation

- Use `requestAnimationFrame` for animation and simulations, with a Play/Pause button.
- When `matchMedia("(prefers-reduced-motion: reduce)").matches` is true, show the final state, or step on a click.

```html
<style>
  .row { display: grid; grid-template-columns: 120px 1fr 96px; align-items: center; gap: 16px; padding: 6px 0; }
  .row output { text-align: right; font-weight: 500; }
  .tile { background: var(--color-surface); border-radius: var(--radius); padding: 14px 16px; }
  .tiles { margin-top: 16px; }
</style>
<label class="row"><span class="label">Loan amount</span><input id="amount" type="range" min="50000" max="1000000" step="5000" value="400000"><output id="amountV"></output></label>
<label class="row"><span class="label">Interest rate</span><input id="rate" type="range" min="1" max="10" step="0.1" value="6"><output id="rateV"></output></label>
<label class="row"><span class="label">Term</span><input id="years" type="range" min="5" max="30" step="5" value="30"><output id="yearsV"></output></label>
<div class="grid tiles" aria-live="polite">
  <div class="tile"><div class="label">Monthly payment</div><div class="stat" id="pay"></div></div>
  <div class="tile"><div class="label">Total interest</div><div class="stat" id="interest"></div></div>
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
