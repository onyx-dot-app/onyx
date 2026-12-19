# Fold

**Import:** `import { Fold } from "@opal/components";`

Content that opens and closes as an accordion item: its height animates, with
the fade alongside. It is the one foldable in Opal. It paints nothing of its
own (no border, background or padding), so the content stays part of whatever
surrounds it: rows folding inside a card stay in the card.

Inside a `Fold.ScrollArea`, a fold also moves with its scroll area: an opening
fold scrolls the area, in the same frame as its own growth, to show as much of
its item as fits. A fold elsewhere only opens and closes.

## Props

| Prop          | Type                     | Default | Description                                                                                                             |
| ------------- | ------------------------ | ------- | ----------------------------------------------------------------------------------------------------------------------- |
| `open`        | `boolean`                | —       | Whether the fold is open                                                                                                |
| `keepMounted` | `boolean`                | `false` | Keep the children while closed (e.g. to keep form state)                                                                |
| `id`          | `string`                 | —       | For a control that points at the fold with `aria-controls`                                                              |
| `peek`        | `Spacing`                | —       | The height that a closed fold keeps, as a spacing step (`N / 4` rem), for long content that shows its start             |
| `frame`       | `(content) => ReactNode` | —       | Wraps the content in a frame (e.g. a bordered box) that grows with the height and stays visible; only the content fades |
| `children`    | `ReactNode`              | —       | The folded content                                                                                                      |

### `Fold.ScrollArea`

| Prop                 | Type                             | Description                                                   |
| -------------------- | -------------------------------- | ------------------------------------------------------------- |
| `scrollContainerRef` | `RefObject<HTMLElement \| null>` | The element that scrolls the folds inside. It adds no element |

## Behaviour

- The height animates in the Web Animations API: one curve each way
  (`FOLD_OPEN_MS`, 300ms, ease-in-out). Opening, the content fades in (180ms)
  once the height has finished; closing, it fades out as the height starts to
  drop. A change mid-animation continues from the current height. Content
  that grows while the fold opens (a streaming body) moves the height's end
  on the same clock, and the scroll's end with it. A fold open from the start
  shows at once. Reduced motion turns the animation off.
- In a scroll area, a CSS height animation fights the browser's scroll
  correction: a tall body collapses from more height than the area shows, and
  the area's own height follows only once its content is shorter than its cap.
  Animating the height itself moves the height, the scroll and the area's
  height in the same frame. Devtools (and a test through CDP) can pause or
  slow the animations.
- Inside a `Fold.ScrollArea`, the area's scroll moves with the fold, on the
  fold's own curve and clock, from the first frame:
  - opening (the pin): it scrolls to show as much of the fold's item (its
    parent element: for a `Line` or a `Collapsible`, the header and the fold)
    as fits, never past the item's top;
  - closing (the unpin): it scrolls to where the area ends up once the body is
    gone, instead of the browser pulling the scroll back at the fold's fastest
    point.
    A scroll by the user against the motion stops it. One fold at a time
    scrolls the area: a fold that starts to scroll it stops the last one's
    scroll, but not its height.
- While its height moves, and while it is closed or capped, the content is
  clipped, not scrolled, so focus or `scrollIntoView` inside an opening fold
  does not move the content. Open and at rest, the fold does not clip, so a
  focus ring at its edge shows whole.
- Closed, the fold takes no space. In a flex parent with a `gap`, put the
  spacing inside the fold's content, or the gap stays around the closed fold.
- Children stay mounted through the closing animation, then drop, so a closed
  fold holds nothing, unless `keepMounted`.
- They drop when the close animation ends, so a busy frame never cuts it
  short.
- The root carries `data-open` (open now), `data-visible` (open or still
  closing, so it has height) and `data-mounted` (its children are mounted,
  which `keepMounted` makes always true). Style on `data-visible` for anything
  that must follow the height.
- While closed or closing, the fold is `inert` and `aria-hidden`.
- With `peek`, a closed fold is capped, not closed: it keeps the height of
  its content up to the cap, keeps its children, does not fade, and is not
  `inert`. Content shorter than the cap shows whole. The fold animates its
  `max-height` between the cap and the full height.
- `CardFold` (`Card` and `SelectCard`) passes its bordered body as the `frame`.
- `Card`, `SelectCard`, `Collapsible`, `Divider` (foldable) and `MessageCard`
  (its bottom section) all fold with it.

## Usage

```tsx
<Fold open={expanded}>
  <CheckList />
</Fold>

// Folds in a scrolling list move with it.
<Fold.ScrollArea scrollContainerRef={listRef}>
  <div ref={listRef} className="max-h-72 overflow-y-auto">
    {items.map((item) => (
      <Collapsible.Root
        key={item.id}
        open={open[item.id] ?? false}
        onOpenChange={(next) => setOpen({ ...open, [item.id]: next })}
      >
        <Collapsible.Header>…</Collapsible.Header>
        <Collapsible.Content>…</Collapsible.Content>
      </Collapsible.Root>
    ))}
  </div>
</Fold.ScrollArea>
```
