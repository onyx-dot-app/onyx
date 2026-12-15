## Module: elicitation

A widget can collect input that multiple choice expresses poorly: a range, several related fields, a configuration, a priority order or a position on a scale. The user sets the values in the widget, then sends them with the widget's button as their next chat message.

For one to four multiple-choice questions, the multiple-choice question tool, when you have it, is the quickest for the user. A widget suits answers that need sliders, numbers, dates, ordering or several fields together.

### How sending works

- `window.onyx.sendPrompt(text)` sends `text` as the user's next message, at once. Call it from the click handler of the widget's button, after the user has set the values. The button is the send action, so its label says so: "Send", "Submit choices", "Send these settings".
- The text is plain text of up to 4,000 characters.
- `show_widget` returns at once, before the user acts. End your reply with a short line that asks the user to make their choices. Their message starts your next turn, and you continue from the values that it states.

### Writing the form

The page styles the form parts:

- The form is a `card`. Each question is a `question` section with an `h4`; sections get hairline dividers.
- Choices are `option` tiles in an `options` row: a `label` with a hidden radio or checkbox inside. A tile with an icon and a word stacks them; a tile with a small glyph, a `strong` name and a `small` note reads as two lines. The checked tile gets an accent ring.
- Fields (dates, numbers, selects) have sensible defaults.
- The last row is `actions`: a `quiet` Skip button on the left and the `primary` send button on the right.
- The message states every value with its label, so the chat history makes sense on its own. For example: "My chart preferences: type: line; colors: highlight one; range: 2026-01-01 to 2026-12-31."

```html
<div class="card">
  <section class="question"><h4>Which chart type do you prefer?</h4>
    <div class="options">
      <label class="option"><input type="radio" name="type" value="Bar" checked>
        <svg viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M6 26V16h5v10M14 26V8h5v18M22 26V12h5v14M4 26h25"/></svg>Bar</label>
      <label class="option"><input type="radio" name="type" value="Line">
        <svg viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M4 22l8-7 6 4 10-11M4 27h25"/></svg>Line</label>
    </div></section>
  <section class="question"><h4>What should the colors emphasize?</h4>
    <div class="options">
      <label class="option"><input type="radio" name="color" value="highlight one" checked>
        <svg viewBox="0 0 32 32"><rect x="5" y="14" width="5" height="12" fill="var(--color-series-muted)"/><rect x="13" y="8" width="5" height="18" fill="var(--color-accent)"/><rect x="21" y="12" width="5" height="14" fill="var(--color-series-muted)"/></svg>
        <span><strong>Highlight one</strong><small class="label">Accent the key series</small></span></label>
      <label class="option"><input type="radio" name="color" value="categorical">
        <svg viewBox="0 0 32 32"><rect x="5" y="14" width="5" height="12" fill="var(--color-series-2)"/><rect x="13" y="8" width="5" height="18" fill="var(--color-series-3)"/><rect x="21" y="12" width="5" height="14" fill="var(--color-series-5)"/></svg>
        <span><strong>Categorical</strong><small class="label">A color per series</small></span></label>
    </div></section>
  <section class="question"><h4>What range should it cover?</h4>
    <div class="options"><input id="from" type="date" value="2026-01-01" aria-label="Start date">
      <input id="to" type="date" value="2026-12-31" aria-label="End date"></div></section>
  <div class="actions"><button class="quiet" id="skip">Skip</button><button class="primary" id="send">Send</button></div>
</div>
<script>
  const pick = (name) => document.querySelector(`input[name=${name}]:checked`).value;
  const value = (id) => document.getElementById(id).value;
  document.getElementById("send").addEventListener("click", () =>
    onyx.sendPrompt(`My chart preferences: type: ${pick("type")}; colors: ${pick("color")}; range: ${value("from")} to ${value("to")}.`));
  document.getElementById("skip").addEventListener("click", () =>
    onyx.sendPrompt("Skip the preferences and use your defaults."));
</script>
```
