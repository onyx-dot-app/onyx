## Module: mockup

A mockup shows how a screen or a component looks and is laid out. Build it in HTML and CSS, with realistic content.

### Layout

- Draw the device or window as a frame: a container with `border: 1px solid var(--color-border)`, `border-radius: var(--radius)` and `background: var(--color-surface)`. A phone frame is about 360 px wide; a desktop frame fills the column.
- Lay out with CSS grid and flexbox, and a spacing scale of 4, 8, 12, 16, 24 and 32 px. Consistent spacing makes a mockup look finished.
- Use a clear type scale: 20–24 px for the page title, 15–16 px for section headings, 14 px for body text and 12 px for metadata. Use font weight and `--color-text-muted`, not many sizes, for hierarchy.
- Primary buttons use `background: var(--color-accent)` with white text; secondary buttons use a border and transparent background.
- Use real-looking content: names, dates, amounts and short sentences that fit the product. Placeholder text such as "Lorem ipsum" hides layout problems.

### Icons and images

- Draw icons as small inline SVGs (16–20 px, `stroke="currentColor"`, `fill="none"`, 1.5 px strokes), so they take the text color.
- Show images as boxes with a soft fill (`--color-border`) and a centered icon, or as simple SVG illustrations.
- Draw avatars as circles with initials.

### Making it feel real

- Controls can respond: tabs switch, toggles flip, menus open. A few lines of JavaScript make the mockup easy to evaluate.
- Show the important states side by side when they matter: empty, loading, filled and error.
- Annotate a design choice with a small numbered marker and a note list under the mockup.

```html
<style>
  .app { font: 14px var(--font-sans); color: var(--color-text); border: 1px solid var(--color-border);
         border-radius: var(--radius); background: var(--color-surface); overflow: hidden; }
  .bar { display: flex; align-items: center; justify-content: space-between; padding: 12px 16px;
         border-bottom: 1px solid var(--color-border); }
  .bar h1 { font-size: 16px; margin: 0; }
  .btn { background: var(--color-accent); color: #fff; border: 0; border-radius: var(--radius);
         padding: 6px 12px; font: inherit; cursor: pointer; }
  .row { display: grid; grid-template-columns: 1fr auto; gap: 4px 12px; padding: 12px 16px;
         border-bottom: 1px solid var(--color-border); }
  .muted { color: var(--color-text-muted); font-size: 12px; }
</style>
<div class="app">
  <div class="bar"><h1>Invoices</h1><button class="btn">New invoice</button></div>
  <div class="row"><strong>Acme Corp</strong><span>$4,200.00</span>
    <span class="muted">INV-1042 · Due Mar 14</span><span class="muted">Sent</span></div>
  <div class="row"><strong>Globex</strong><span>$1,150.00</span>
    <span class="muted">INV-1041 · Due Mar 2</span><span style="color: var(--color-negative)">Overdue</span></div>
</div>
```
