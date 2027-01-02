## Module: mockup

A mockup shows how a screen, a component or a bounded object looks and is laid out: an app screen, a settings page, a pricing comparison, a contact record, a receipt, a modal. Build it in HTML and CSS, with realistic content, in the Onyx look.

### Presentation

- **Contained mockups** (a phone screen, a single card, a modal, a small component) sit on a stage: a `div` with `background: var(--color-surface)`, `border-radius: var(--radius)`, 24px padding, and the mockup centered in it. The stage separates the mockup from the answer around it.
- **Full-width mockups** (a dashboard, a settings page, a data table) fill the column without a stage. Draw the window as a `card` with `padding: 0` and `overflow: hidden`.
- **A phone screen** is a `card` about 360px wide (`max-width: 360px; margin: 0 auto`), with `padding: 0`, `overflow: hidden` and a 24px radius. A desktop frame fills the column.
- **A bounded object** (a record, a receipt, an order) is one `card` that holds the whole object.

### Layout

- Lay out with CSS grid and flexbox. Use `minmax(0, 1fr)` for flexible grid columns, so long content cannot push a column past the frame.
- Spacing scale: 4, 8, 12, 16, 24 and 32px. Use 8–12px inside a component and 16–24px between components.
- A row of cards: `display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px`. It wraps on narrow screens.
- Everything sits in the document flow, so the frame grows to fit it.
- **A modal or a menu** sits in a faux viewport: an in-flow `div` with `min-height: 360px`, `background: color-mix(in srgb, var(--color-text) 40%, transparent)`, `border-radius: var(--radius)` and flexbox centering, with the dialog `card` inside it on a `--color-background` fill.

### Type

- 20px for a page title, 15–17px for section headings, 14px for body text and 13px for metadata. All headings are weight 500.
- Hierarchy comes from weight 500 and from `--color-text-muted`, with few sizes.
- Sentence case for every title, button, tab and label.
- Tables, prices and other numbers in columns use tabular numbers.

### Components

**Buttons.** `<button class="primary">` is the main action, filled in the text color. A plain `<button>` is a secondary action with a hairline border. `<button class="quiet">` is a muted action without a border. One primary button per view.

**Badges.** A small pill: `font-size: 12px; padding: 2px 8px; border-radius: 999px`. Color it with a tone (`class="tone-3"` with `background: var(--tone-fill); color: var(--tone-text)`), or with an accent fill and `--color-on-accent` text for the one badge to notice.

**Avatars.** A 32–44px circle with initials at 14px weight 500, on a tone fill with tone text.

**Lists.** Rows with `display: grid; grid-template-columns: auto minmax(0, 1fr) auto`, 12px vertical padding, and a 1px `--color-border` line between rows. A row holds a leading icon or avatar, a two-line text block (name, then a 13px muted line) and a trailing value or badge.

**Navigation.** A top bar with the title on the left and the actions on the right, over a 1px bottom border. Tabs are buttons with `aria-pressed` in a row; the current one has weight 500, `--color-text`, and a 2px bottom border in `--color-text`.

**Fields.** Native inputs, selects and textareas already look like Onyx: a filled background, a 1px border and an 8px radius. Put a 13px label above each field.

**Metric tiles.** A `grid` of `tile` elements, each with a `label` and a `stat`.

**Icons.** Tabler outline icons at 16–20px: `<i class="ti ti-settings" aria-hidden="true"></i>`. They take the text color.

**Images.** A box with a `--color-surface` fill, the radius of its context and a centered `ti-photo` icon in `--color-text-muted`, or a simple SVG illustration.

### Compare options

For "compare these plans" or "help me choose between these tools":

- One `card` per option, side by side in a wrapping grid. The cards have the same structure, so the reader compares row by row: name, price or key number, a one-line summary, then the features as a list.
- Each option has a leading icon at 20px that fits it.
- The recommended option has a `border: 2px solid var(--color-accent)` and a small badge ("Recommended") in its title row, so its rows stay level with the other cards. Its fill is the same as the others.
- Mark included features with `ti-check` in `--color-positive` and missing ones with `ti-minus` in `--color-text-muted`, with the feature text in both cases.
- A button per card can hand the choice to the chat: `sendPrompt("Tell me more about the Team plan")`. It ends with the `ti-arrow-up-right` icon, and reads "Sent" after the send.
- When a plain comparison table answers the question, write it as a markdown table in the reply.

### Data records

For a contact, an order, a ticket or a receipt:

- One `card`. The header has the avatar or icon, the name at 15px weight 500, and a 13px muted line under it.
- Then a hairline divider and the fields as rows: a muted label on the left and the value on the right.
- Links in values are `<a href="https://…">`: a click asks the user to confirm, then opens.

### Realistic content

- Use real-looking names, dates, amounts and short sentences that fit the product. Real content shows how the layout holds up.
- Show the states that matter side by side when the user asks about them: empty, loading, filled and error.
- Annotate a design choice with a small numbered marker on the mockup and a numbered note list under it.

### Making it respond

- Controls can respond: tabs switch, toggles flip, menus open. A few lines of script make a mockup easy to evaluate.
- State panels are the one exception to visible markup: the first tab's panel is visible, and the other panels, closed menus and other states start with the `hidden` attribute.
- A toggle or a segmented control is a `button` with `aria-pressed`; the frame styles `aria-pressed="true"` as pressed.
- Write a mockup's content in markup, so it streams in; scripts only switch states.

### Example: compare options

```html
<style>
  .plans { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }
  .plan { display: flex; flex-direction: column; gap: 8px; }
  .plan.recommended { border: 2px solid var(--color-accent); }
  .plan .price { font-size: 26px; font-weight: 500; font-variant-numeric: tabular-nums; }
  .plan ul { list-style: none; margin: 4px 0 8px; padding: 0; display: grid; gap: 6px; font-size: 13px; }
  .plan li { display: flex; gap: 6px; align-items: center; }
  .plan button { margin-top: auto; }
  .plan h3 { display: flex; align-items: center; gap: 6px; margin: 0; }
  .badge { margin-inline-start: auto; font-size: 12px; font-weight: 400; padding: 2px 8px; border-radius: 999px; background: var(--color-accent); color: var(--color-on-accent); }
</style>
<div class="plans">
  <div class="card plan">
    <h3><i class="ti ti-user" aria-hidden="true"></i> Starter</h3>
    <div class="price">$0</div>
    <span class="label">For one person trying it out</span>
    <ul>
      <li><i class="ti ti-check" style="color: var(--color-positive)" aria-hidden="true"></i>3 projects</li>
      <li><i class="ti ti-check" style="color: var(--color-positive)" aria-hidden="true"></i>Community support</li>
      <li style="color: var(--color-text-muted)"><i class="ti ti-minus" aria-hidden="true"></i>Single sign-on</li>
    </ul>
    <button type="button" data-plan="Starter">Ask about Starter <i class="ti ti-arrow-up-right" aria-hidden="true"></i></button>
  </div>
  <div class="card plan recommended">
    <h3><i class="ti ti-users" aria-hidden="true"></i> Team <span class="badge">Recommended</span></h3>
    <div class="price">$12</div>
    <span class="label">Per user per month</span>
    <ul>
      <li><i class="ti ti-check" style="color: var(--color-positive)" aria-hidden="true"></i>Unlimited projects</li>
      <li><i class="ti ti-check" style="color: var(--color-positive)" aria-hidden="true"></i>Email support</li>
      <li style="color: var(--color-text-muted)"><i class="ti ti-minus" aria-hidden="true"></i>Single sign-on</li>
    </ul>
    <button type="button" class="primary" data-plan="Team">Ask about Team <i class="ti ti-arrow-up-right" aria-hidden="true"></i></button>
  </div>
  <div class="card plan">
    <h3><i class="ti ti-building" aria-hidden="true"></i> Enterprise</h3>
    <div class="price">$30</div>
    <span class="label">Per user per month</span>
    <ul>
      <li><i class="ti ti-check" style="color: var(--color-positive)" aria-hidden="true"></i>Unlimited projects</li>
      <li><i class="ti ti-check" style="color: var(--color-positive)" aria-hidden="true"></i>Priority support</li>
      <li><i class="ti ti-check" style="color: var(--color-positive)" aria-hidden="true"></i>Single sign-on</li>
    </ul>
    <button type="button" data-plan="Enterprise">Ask about Enterprise <i class="ti ti-arrow-up-right" aria-hidden="true"></i></button>
  </div>
</div>
<script>
  document.querySelectorAll("[data-plan]").forEach((button) =>
    button.addEventListener("click", () => {
      sendPrompt(`Tell me more about the ${button.dataset.plan} plan and who it suits.`);
      button.textContent = "Sent";
      button.disabled = true;
    }));
</script>
```

### Example: phone screen with tabs

```html
<style>
  .stage { background: var(--color-surface); border-radius: var(--radius); padding: 24px; }
  .phone { max-width: 360px; margin: 0 auto; padding: 0; overflow: hidden; border-radius: 24px; background: var(--color-background); }
  .bar { display: flex; align-items: center; justify-content: space-between; padding: 16px 20px 8px; }
  .bar h1 { margin: 0; }
  .tabs { display: flex; gap: 16px; padding: 0 20px; border-bottom: 1px solid var(--color-border); }
  .tabs button { border: 0; border-radius: 0; padding: 8px 0; color: var(--color-text-muted); font-weight: 400; background: none; }
  .tabs button[aria-pressed="true"] { color: var(--color-text); font-weight: 500; box-shadow: inset 0 -2px 0 var(--color-text); }
  .row { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 12px; align-items: center; padding: 12px 20px; }
  .row + .row { border-top: 1px solid var(--color-border); }
  .avatar { width: 36px; height: 36px; border-radius: 50%; display: grid; place-items: center; font-weight: 500; background: var(--tone-fill); color: var(--tone-text); }
  .row strong { display: block; font-weight: 500; }
  .pill { font-size: 12px; padding: 2px 8px; border-radius: 999px; background: var(--tone-fill); color: var(--tone-text); }
</style>
<div class="stage">
  <div class="card phone">
    <div class="bar"><h1>Inbox</h1><button type="button" class="quiet" aria-label="Search"><i class="ti ti-search" aria-hidden="true"></i></button></div>
    <div class="tabs" role="group" aria-label="Inbox view">
      <button type="button" aria-pressed="true" data-tab="open">Open</button>
      <button type="button" aria-pressed="false" data-tab="done">Done</button>
    </div>
    <div data-panel="open">
      <div class="row"><span class="avatar tone-2">MR</span><span><strong>Maya Rodriguez</strong><span class="label">Contract renewal for Q3</span></span><span class="pill tone-4">Due today</span></div>
      <div class="row"><span class="avatar tone-6">JL</span><span><strong>James Lee</strong><span class="label">Updated the onboarding doc</span></span><span class="label">9:41</span></div>
      <div class="row"><span class="avatar tone-1">AK</span><span><strong>Aisha Khan</strong><span class="label">Question about invoice 1042</span></span><span class="label">Mon</span></div>
    </div>
    <div data-panel="done" hidden>
      <div class="row"><span class="avatar tone-7">TB</span><span><strong>Tom Baker</strong><span class="label">Access request approved</span></span><span class="pill tone-3">Done</span></div>
    </div>
  </div>
</div>
<script>
  const tabs = document.querySelectorAll("[data-tab]");
  tabs.forEach((tab) => tab.addEventListener("click", () => {
    tabs.forEach((t) => t.setAttribute("aria-pressed", String(t === tab)));
    document.querySelectorAll("[data-panel]").forEach((panel) => (panel.hidden = panel.dataset.panel !== tab.dataset.tab));
  }));
</script>
```

### Example: data record

```html
<style>
  .fields { font-size: 13px; }
  .fields tr:last-child td { border-bottom: 0; }
</style>
<div class="card" style="max-width: 440px">
  <div style="display: flex; align-items: center; gap: 12px; margin-bottom: 16px">
    <span class="tone-2" style="width: 44px; height: 44px; border-radius: 50%; display: grid; place-items: center; font-weight: 500; background: var(--tone-fill); color: var(--tone-text)">MR</span>
    <div><div style="font-size: 15px; font-weight: 500">Maya Rodriguez</div><div class="label">VP of Engineering, Acme Corp</div></div>
  </div>
  <table class="fields">
    <tr><td class="label"><i class="ti ti-mail" aria-hidden="true"></i> Email</td><td style="text-align: end">maya.rodriguez@acme.example</td></tr>
    <tr><td class="label"><i class="ti ti-phone" aria-hidden="true"></i> Phone</td><td style="text-align: end">+1 415 555 0172</td></tr>
    <tr><td class="label"><i class="ti ti-calendar" aria-hidden="true"></i> Last meeting</td><td style="text-align: end">Mar 14, 2026</td></tr>
    <tr><td class="label"><i class="ti ti-currency-dollar" aria-hidden="true"></i> Open pipeline</td><td style="text-align: end">$184,000</td></tr>
  </table>
</div>
```

### Checklist

1. A contained mockup sits on a stage; a full-width one fills the column.
2. Realistic content; sentence case; one primary button per view.
3. Colors are variables and tones; badges and avatars use `--tone-fill` and `--tone-text`.
4. Layout is grid or flex with `minmax(0, 1fr)`, in the document flow; it wraps at 340px.
5. Icons are Tabler outline classes with `aria-hidden="true"`; icon-only buttons have an `aria-label`.
6. Static content is markup; scripts only switch states.
