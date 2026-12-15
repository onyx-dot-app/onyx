## Module: mockup

A mockup shows how a screen or a component looks and is laid out. Build it in HTML and CSS, with realistic content.

### Layout

- Draw the device or window as a `card` with `padding: 0` and `overflow: hidden`. A phone frame is about 360px wide; a desktop frame fills the column.
- Lay out with CSS grid and flexbox, and a spacing scale of 4, 8, 12, 16, 24 and 32 px. Consistent spacing makes a mockup look finished.
- Use a clear type scale: 20px for the page title, 15–16px for section headings, 14px for body text and 13px for metadata. Hierarchy comes from weight 500 and `--color-text-muted`, with few sizes.
- `<button class="primary">` is the main action and a plain `<button>` a secondary one. An accent fill, such as a selected tab or a badge, takes `--color-on-accent` text.
- Use real-looking content: names, dates, amounts and short sentences that fit the product. Real content shows how the layout holds up.

### Icons and images

- Draw icons as small inline SVGs (16–20px, `stroke="currentColor"`, `fill="none"`, 1.5px strokes), so they take the text color.
- Show images as boxes with a soft fill (`--color-border`) and a centered icon, or as simple SVG illustrations.
- Draw avatars as circles with initials.

### Making it feel real

- Controls can respond: tabs switch, toggles flip, menus open. A few lines of JavaScript make the mockup easy to evaluate.
- Show the important states side by side when they matter: empty, loading, filled and error.
- Annotate a design choice with a small numbered marker and a note list under the mockup.

```html
<style>
  .bar { display: flex; align-items: center; justify-content: space-between; padding: 14px 20px;
         border-bottom: 1px solid var(--color-border); }
  .bar h1 { font-size: 16px; margin: 0; }
  .row { display: grid; grid-template-columns: 1fr auto; gap: 2px 12px; padding: 12px 20px; }
  .row + .row { border-top: 1px solid var(--color-border); }
  .badge { font-size: 12px; padding: 2px 8px; border-radius: 999px; background: var(--color-accent); color: var(--color-on-accent); }
</style>
<div class="card" style="padding: 0; overflow: hidden">
  <div class="bar"><h1>Invoices</h1><button class="primary">New invoice</button></div>
  <div class="row"><strong>Acme Corp</strong><span>$4,200.00</span>
    <span class="label">INV-1042 · Due Mar 14</span><span class="badge">Sent</span></div>
  <div class="row"><strong>Globex</strong><span>$1,150.00</span>
    <span class="label">INV-1041 · Due Mar 2</span><span class="label" style="color: var(--color-negative)">Overdue</span></div>
</div>
```
