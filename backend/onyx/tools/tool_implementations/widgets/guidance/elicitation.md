## Module: elicitation

A form collects the input that you need before you can do the task well: a range, several related choices, dates, a budget, a priority order or a position on a scale. The user sets the values in the visual and sends them as their next chat message.

For one to four simple multiple-choice questions, the multiple-choice question tool, when you have it, is the quickest for the user. A form suits answers that need sliders, numbers, dates, several selections or a few related fields together.

### Infer first

Before you draw a form, read the conversation and any attached files. Ask only for what you cannot determine. When the user already said "for my team of five", the form has no team size question. A form with two good questions beats one with six where four are already answered. When you can infer everything, skip the form and do the task.

### Files

A form has no file field, and a form message carries no attachments. When you need a document, a spreadsheet or an image, ask the user in your reply to attach it in the chat box and send it as its own message; the form collects the rest.

### Questions

Write each prompt as a question from you, in sentence case, not as a field label:

| Field label | Question |
|---|---|
| Budget | What budget per person should I plan for? |
| Dates | When are you traveling? |
| Interests | What do you want to spend time on? |

### The shell

```
<div class="card">
  <section class="question"><h4>Question?</h4> … the input … </section>
  <section class="question"><h4>Question?</h4> … the input … </section>
  <div class="actions"><button type="button" class="quiet" id="skip">Skip</button><button type="button" class="primary" id="send">Send</button></div>
</div>
```

- The form is one `card`. A card that holds `question` sections loses its padding, so the sections and the button row run to its edges.
- Each question is a `question` section: 16px 20px padding, a hairline divider between sections, and an `h4` with the question.
- The last row is `actions`: a `quiet` Skip button on the left and the `primary` send button on the right, over a hairline.
- Every button has `type="button"`.
- Keep this rhythm for every form: question, input, question, input, then the button row. Choose the input of each question to fit its answer.

### Choice formats

Choices are `option` tiles in an `options` row. Each tile is a `label` with a hidden radio (one answer) or checkbox (several answers) inside it. The checked tile gets an accent ring, and the tiles respond while the form is still streaming. Give each input a `name` and a clean `value`, and mark the default with `checked`.

| The answer | Format |
|---|---|
| A short label, up to three words, without a natural icon | Pills |
| A category with a clear icon | Icon tiles |
| A choice that needs a one-line note | Two-line tiles |
| An output, a layout or a chart type | Preview tiles with a small drawing |
| A date or a range of dates | Date fields |
| A quantity or a position on a scale | A slider with labels at both ends |
| A number with a unit | A number field |
| Free text | A textarea with a placeholder that gives a real example, and `maxlength="1000"` |

When a form has three or more choice questions, vary the formats: at least one uses tiles with icons or notes. A form where every question is a row of pills reads flat.

**Pills.** Tiles with text only, made compact with one style rule:

```
<style>.pills .option { min-width: 0; padding: 8px 14px; font-weight: 400; }</style>
<div class="options pills">
  <label class="option"><input type="radio" name="pace" value="Relaxed" checked>Relaxed</label>
  <label class="option"><input type="radio" name="pace" value="Balanced">Balanced</label>
</div>
```

**Icon tiles.** A tile with an icon and a word stacks them in a column, at least 96px wide: `<label class="option"><input type="checkbox" name="interest" value="Food"><i class="ti ti-tools-kitchen-2" style="font-size: 24px" aria-hidden="true"></i>Food</label>`. Pick the icon that fits each option best.

**Two-line tiles.** A tile with a `strong` name lays out in a row: an icon or a 32px glyph, then the name and a `small` note under it: `<label class="option"><input type="radio" name="plan" value="Team"><i class="ti ti-users" style="font-size: 24px" aria-hidden="true"></i><span><strong>Team</strong><small class="label">Shared projects</small></span></label>`.

**Preview tiles.** An inline `svg` in the tile shows what the choice looks like: a few bars for a bar chart, lines for a document, a grid for a table. The frame sizes it to 32 × 32. Draw with `stroke="currentColor"`, or with series colors when the color is the point of the choice.

**Other.** When the list may miss the user's answer, add a last option with the value "Other" and a text field after the row. A rule in the style shows the field when that option is checked, also while the form streams: `.question:not(:has(input[value="Other"]:checked)) .other { display: none; }`.

**Dates.** `<input type="date">` fields with sensible defaults, side by side in an `options` row, each with an `aria-label` such as "Start date".

**Sliders.** A `slider-row`, or a slider with the low and high meaning under its ends ("Rough draft" and "Polished", "$0" and "$10,000"). A scale of 1 to 5 is a slider, not five pills.

### Validation

- Check the answers in the send handler before you send. Required choices are made, numbers are in range, the end date is after the start date.
- For a problem, show a 13px message in `--color-negative` in that question's section, set `aria-invalid="true"` on the field, and stop. Clear the message when the user changes that question.
- Optional questions that the user left empty are left out of the message, or stated as "no preference".

### The message

- `sendPrompt(text)` sends the text as the user's next message. Call it from the send button's click handler.
- The message starts with what the form is about, then states every answer with its question in a few words: "Trip details: pace: relaxed; interests: food, museums; dates: 2026-05-02 to 2026-05-09; budget: $2,500 per person."
- Values are readable: names, not codes; dates and amounts formatted; several selections joined with commas. The chat history then makes sense on its own.
- Skip sends a fixed text that you write: "Skip the trip details and choose sensible defaults."
- The text is plain text of up to 4,000 characters; a longer message is dropped. Give each text input `maxlength="200"` and each textarea `maxlength="1000"`, and use at most three textareas, so all its fields together stay under 4,000 characters. Every message then sends.
- After the send, the send button reads "Sent" and is disabled, and so is Skip.

### After the call

`show_widget` returns at once, before the user acts. End your reply with one short line that asks the user to answer, such as "Pick what suits you, or skip and I'll choose.", and call no other tool. The user's message starts your next turn: continue from the values that it states. After a skip, go ahead with sensible defaults and say which ones you chose.

### Example: trip details

```html
<style>
  .pills .option { min-width: 0; padding: 8px 14px; font-weight: 400; }
  .question:not(:has(input[value="Other"]:checked)) .other { display: none; }
  .error { font-size: 13px; color: var(--color-negative); }
  .error:empty { display: none; }
</style>
<div class="card">
  <section class="question"><h4>What pace do you want?</h4>
    <div class="options pills">
      <label class="option"><input type="radio" name="pace" value="relaxed" checked>Relaxed</label>
      <label class="option"><input type="radio" name="pace" value="balanced">Balanced</label>
      <label class="option"><input type="radio" name="pace" value="packed">Packed</label>
    </div></section>
  <section class="question"><h4>What do you want to spend time on?</h4>
    <div class="options">
      <label class="option"><input type="checkbox" name="interest" value="food" checked><i class="ti ti-tools-kitchen-2" style="font-size: 24px" aria-hidden="true"></i>Food</label>
      <label class="option"><input type="checkbox" name="interest" value="museums"><i class="ti ti-building-bank" style="font-size: 24px" aria-hidden="true"></i>Museums</label>
      <label class="option"><input type="checkbox" name="interest" value="nature"><i class="ti ti-trees" style="font-size: 24px" aria-hidden="true"></i>Nature</label>
      <label class="option"><input type="checkbox" name="interest" value="Other"><i class="ti ti-dots" style="font-size: 24px" aria-hidden="true"></i>Other</label>
    </div>
    <input class="other" id="otherInterest" type="text" maxlength="200" placeholder="e.g. live music" aria-label="Other interest"></section>
  <section class="question"><h4>Where should you stay?</h4>
    <div class="options">
      <label class="option"><input type="radio" name="stay" value="city center" checked><i class="ti ti-building-skyscraper" style="font-size: 24px" aria-hidden="true"></i><span><strong>City center</strong><small class="label">Walk everywhere</small></span></label>
      <label class="option"><input type="radio" name="stay" value="quiet neighborhood"><i class="ti ti-home" style="font-size: 24px" aria-hidden="true"></i><span><strong>Quiet area</strong><small class="label">Short tram ride</small></span></label>
    </div></section>
  <section class="question"><h4>When are you traveling?</h4>
    <div class="options"><input id="start" type="date" value="2026-05-02" aria-label="Start date">
      <input id="end" type="date" value="2026-05-09" aria-label="End date"></div>
    <span class="error" id="dateError" aria-live="polite"></span></section>
  <section class="question"><h4>What budget per person should I plan for?</h4>
    <label class="slider-row"><span>Budget</span><input id="budget" type="range" min="500" max="10000" step="250" value="2500"><output id="budgetV">$2,500</output></label></section>
  <div class="actions"><button type="button" class="quiet" id="skip">Skip</button><button type="button" class="primary" id="send">Send <i class="ti ti-arrow-up-right" aria-hidden="true"></i></button></div>
</div>
<script>
  const money = (v) => "$" + Number(v).toLocaleString();
  const value = (id) => document.getElementById(id).value;
  const picked = (name) => [...document.querySelectorAll(`input[name="${name}"]:checked`)].map((input) =>
    input.value === "Other" ? value("otherInterest").trim() || "other" : input.value);
  const dateError = document.getElementById("dateError");
  document.getElementById("budget").addEventListener("input", (e) => (document.getElementById("budgetV").textContent = money(e.target.value)));
  for (const id of ["start", "end"]) {
    document.getElementById(id).addEventListener("input", () => {
      dateError.textContent = "";
      for (const field of ["start", "end"]) document.getElementById(field).removeAttribute("aria-invalid");
    });
  }
  document.getElementById("send").addEventListener("click", () => {
    const bad = !value("start") ? "start" : !value("end") || value("end") <= value("start") ? "end" : null;
    if (bad) {
      dateError.textContent = bad === "start" ? "Choose a start date." : "Choose an end date after the start date.";
      document.getElementById(bad).setAttribute("aria-invalid", "true");
      return;
    }
    const interests = picked("interest");
    sendPrompt(`Trip details: pace: ${picked("pace")[0]}; interests: ${interests.length ? interests.join(", ") : "no preference"}; stay: ${picked("stay")[0]}; dates: ${value("start")} to ${value("end")}; budget: ${money(value("budget"))} per person.`);
    done("send");
  });
  document.getElementById("skip").addEventListener("click", () => {
    sendPrompt("Skip the trip details and choose sensible defaults.");
    done("skip");
  });
  function done(id) {
    document.getElementById(id).textContent = "Sent";
    for (const b of ["send", "skip"]) document.getElementById(b).disabled = true;
  }
</script>
```

### Checklist

1. Every question asks for something that you cannot infer, phrased as a question.
2. One `card` of `question` sections and one `actions` row: Skip on the left, the primary send button on the right.
3. Each choice has a format that fits it; three or more choice questions use more than one format.
4. Defaults are set; required answers are checked before sending, with an inline message.
5. The message names the subject and states every answer in readable words.
6. The reply ends with one short line that asks the user to answer.
