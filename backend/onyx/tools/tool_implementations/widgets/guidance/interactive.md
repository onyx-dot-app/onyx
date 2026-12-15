## Module: interactive

Interactive visuals let the user explore: calculators, simulations, explainers with sliders, sortable tables and small tools.

### Structure

- Put the controls first and the result right under them, so the user sees the effect of each change.
- Keep state in one JavaScript object, and write one `render()` function that updates the page from it. Every control changes the state and calls `render()`. This keeps the visual consistent and easy to read.
- Run `render()` once at the start with sensible default values, so the visual shows a useful result before the user acts.
- Update on `input` events for sliders and text fields, so results follow the user's hand.

### Controls

- Use native elements: `<input type="range">`, `<input type="number">`, `<select>`, `<button>`, checkboxes and radio groups. They work with the keyboard and screen readers.
- Give each control a `<label>` and show its current value next to it, with the unit.
- Style controls with the theme: `accent-color: var(--color-accent)` for ranges and checkboxes, and a `--color-surface` background with a `--color-border` border for fields.
- Format numbers for people: `toLocaleString()`, currency, percent and fixed decimals.

### Animation

- Use `requestAnimationFrame` for animation and simulations, with a Play/Pause button.
- Respect the user's motion setting: when `matchMedia("(prefers-reduced-motion: reduce)").matches` is true, show the final state, or step only on a click.

```html
<style>
  .calc { font: 14px var(--font-sans); color: var(--color-text); display: grid; gap: 12px; }
  .calc label { display: grid; grid-template-columns: 140px 1fr 90px; align-items: center; gap: 12px; }
  .calc input { accent-color: var(--color-accent); }
  .out { padding: 12px 16px; border-radius: var(--radius); background: var(--color-surface);
         border: 1px solid var(--color-border); }
  .out strong { font-size: 22px; }
</style>
<div class="calc">
  <label>Loan amount <input id="amount" type="range" min="50000" max="1000000" step="5000" value="400000"><span id="amountV"></span></label>
  <label>Interest rate <input id="rate" type="range" min="1" max="10" step="0.1" value="6"><span id="rateV"></span></label>
  <label>Term (years) <input id="years" type="range" min="5" max="30" step="5" value="30"><span id="yearsV"></span></label>
  <div class="out" aria-live="polite">Monthly payment <strong id="pay"></strong></div>
</div>
<script>
  const state = { amount: 400000, rate: 6, years: 30 };
  const money = (v) => v.toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 0 });
  const show = (id, text) => (document.getElementById(id).textContent = text);
  function render() {
    const r = state.rate / 100 / 12, n = state.years * 12;
    show("amountV", money(state.amount));
    show("rateV", state.rate.toFixed(1) + "%");
    show("yearsV", state.years);
    show("pay", money((state.amount * r) / (1 - Math.pow(1 + r, -n))));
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
