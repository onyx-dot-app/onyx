## Module: elicitation

A widget can collect input that multiple choice expresses poorly: a range, several related fields, a configuration, a priority order or a position on a scale. The user sets the values in the widget, then sends them with the widget's button as their next chat message.

For one to four multiple-choice questions, the multiple-choice question tool, when you have it, is the quickest for the user. A widget suits answers that need sliders, numbers, dates, ordering or several fields together.

### How sending works

- `window.onyx.sendPrompt(text)` sends `text` as the user's next message, at once. Call it from the click handler of the widget's button, after the user has set the values. The button is the send action, so its label says so: "Send", "Submit choices", "Send these settings".
- The text is plain text of up to 4,000 characters.
- `show_widget` returns at once, before the user acts. End your reply with a short line that asks the user to make their choices. Their message starts your next turn, and you continue from the values that it states.

### Writing the form

- Group the fields in one `card`, each question as a short heading with its options under it, and dividers (`border-top: 1px solid var(--color-border)`) between questions.
- Options read well as tiles: a `<label>` around a hidden radio or checkbox, with a 1px border, 12px radius, and a `--color-accent` border when checked (`label:has(input:checked)`).
- Give every field a sensible default.
- Put a muted "Skip" button and the primary send button on the last row.
- Build a complete, readable message that states every value with its label, so the chat history makes sense on its own. For example: "My chart preferences: type: line; colors: highlight one series; range: 2026-01-01 to 2026-12-31."

```html
<style>
  .q { padding: 16px 20px; }
  .q + .q { border-top: 1px solid var(--color-border); }
  .q h4 { margin-bottom: 10px; }
  .opts { display: flex; flex-wrap: wrap; gap: 8px; }
  .opt { border: 1px solid var(--color-border); border-radius: var(--radius); padding: 10px 16px; cursor: pointer; }
  .opt:has(input:checked) { border-color: var(--color-accent); }
  .opt input { position: absolute; opacity: 0; }
  .end { display: flex; justify-content: space-between; padding: 12px 20px; border-top: 1px solid var(--color-border); }
</style>
<div class="card" style="padding: 0">
  <div class="q"><h4>Which chart type do you prefer?</h4>
    <div class="opts" id="type"></div></div>
  <div class="q"><h4>What range should it cover?</h4>
    <div class="opts"><input id="from" type="date" value="2026-01-01" aria-label="Start date">
      <input id="to" type="date" value="2026-12-31" aria-label="End date"></div></div>
  <div class="end"><button id="skip">Skip</button><button class="primary" id="send">Send</button></div>
</div>
<script>
  const types = ["Bar", "Line", "Area", "Pie"];
  document.getElementById("type").innerHTML = types.map((t, i) =>
    `<label class="opt"><input type="radio" name="type" value="${t}" ${i === 0 ? "checked" : ""}>${t}</label>`).join("");
  const value = (id) => document.getElementById(id).value;
  document.getElementById("send").addEventListener("click", () => {
    const type = document.querySelector("input[name=type]:checked").value;
    onyx.sendPrompt(`My chart preferences: type: ${type}; range: ${value("from")} to ${value("to")}.`);
  });
  document.getElementById("skip").addEventListener("click", () =>
    onyx.sendPrompt("Skip the preferences and use your defaults."));
</script>
```
