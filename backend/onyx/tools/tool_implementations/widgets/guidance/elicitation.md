## Module: elicitation

A widget can collect input that multiple choice expresses poorly: a range, several related fields, a configuration, a priority order or a position on a scale. The user sets the values in the widget, then sends them as their next chat message.

For one to four multiple-choice questions, the multiple-choice question tool, when you have it, is the quickest for the user. A widget suits answers that need sliders, numbers, ordering or several fields together.

### How sending works

- `window.onyx.sendPrompt(text)` proposes `text` as the user's next message. Onyx shows the exact text under the widget with **Send** and **Cancel**, and the message goes to the chat only when the user clicks Send.
- Call it from a button click, after the user has set the values. A call that the user did not start with a click in the widget shows nothing.
- The text is plain text of up to 4,000 characters.
- `show_widget` returns at once, before the user acts. End your reply with a short line that asks the user to set the values. Their message starts your next turn, and you continue from the values that it states.

### Writing the form

- Start with a one-line instruction, then the fields, grouped and labeled, with sensible defaults.
- Show the current value of each slider, with its unit.
- End with one clear button whose label says what happens, such as "Send these settings".
- Build a complete, readable message that states every value with its label, so the chat history makes sense on its own and you can act on it without the widget. For example: "My trip preferences: budget $2,000–3,000; 7 nights; pace: relaxed; priorities in order: food, museums, hiking."
- After a click, show "Proposed — confirm below" next to the button, so the user knows where to look.

```html
<style>
  .form { font: 14px var(--font-sans); color: var(--color-text); display: grid; gap: 12px; }
  .form label { display: grid; grid-template-columns: 120px 1fr 70px; align-items: center; gap: 12px; }
  .form input { accent-color: var(--color-accent); }
  .form select { font: inherit; color: inherit; background: var(--color-surface);
                 border: 1px solid var(--color-border); border-radius: var(--radius); padding: 4px 8px; }
  .send { justify-self: start; background: var(--color-accent); color: #fff; border: 0;
          border-radius: var(--radius); padding: 8px 14px; font: inherit; cursor: pointer; }
  .note { color: var(--color-text-muted); font-size: 12px; }
</style>
<div class="form">
  <div>Set your trip preferences, then send them.</div>
  <label>Budget (USD) <input id="budget" type="range" min="500" max="10000" step="250" value="3000"><span id="budgetV"></span></label>
  <label>Nights <input id="nights" type="range" min="2" max="21" value="7"><span id="nightsV"></span></label>
  <label>Pace <select id="pace"><option>relaxed</option><option>balanced</option><option>packed</option></select><span></span></label>
  <div><button class="send" id="send">Send these preferences</button> <span class="note" id="note"></span></div>
</div>
<script>
  const value = (id) => document.getElementById(id).value;
  function render() {
    document.getElementById("budgetV").textContent = "$" + Number(value("budget")).toLocaleString();
    document.getElementById("nightsV").textContent = value("nights");
  }
  document.querySelectorAll("input").forEach((el) => el.addEventListener("input", render));
  document.getElementById("send").addEventListener("click", () => {
    window.onyx.sendPrompt(
      `My trip preferences: budget $${Number(value("budget")).toLocaleString()}; ` +
      `${value("nights")} nights; pace: ${value("pace")}.`
    );
    document.getElementById("note").textContent = "Proposed — confirm below";
  });
  render();
</script>
```
