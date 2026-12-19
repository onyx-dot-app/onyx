# StickyBox

**Import:** `import { StickyBox } from "@opal/layouts";`

A block that pins to the top or bottom of its scroll container as the page scrolls past it. It sits on the `--z-sticky` level, above content and above a page's `z-10` details such as tab underlines.

## Usage

```tsx
<StickyBox.Item stick="top" inset={2} active={hasChanges} shadow>
  <MessageCard variant="warning" title="Changes require a re-index." />
</StickyBox.Item>
```

## Props

| Prop        | Type                       | Default | Description                                                                                                       |
| ----------- | -------------------------- | ------- | ----------------------------------------------------------------------------------------------------------------- |
| `stick`     | `"top" \| "bottom"`        | `"top"` | The edge of the scroll container the box pins to                                                                  |
| `inset`     | `Spacing`                  | `0`     | Gap kept from that edge while pinned, as a spacing step (`N / 4` rem)                                             |
| `active`    | `boolean`                  | `true`  | Whether the box sticks at all; off, it is a plain block in the flow                                               |
| `shadow`    | `boolean`                  | `false` | Cast a shadow while pinned; it follows the shape of the content, so a rounded card stays rounded                  |
| `children`  | `ReactNode`                | —       | What pins                                                                                                         |
| `ref`       | `Ref<HTMLDivElement>`      | —       | Ref forwarded to the root `<div>`                                                                                 |
| `handleRef` | `Ref<StickyBoxItemHandle>` | —       | Actions on the box: `scrollToPlace()` smoothly scrolls its place in the flow to where it is pinned, then resolves |

## Behaviour

- **Pinned state.** CSS has no "is pinned" state, so with `shadow` the box measures its place in the flow and compares each scroll of the nearest scrolling ancestor with it. Once the scroll passes that place, the box is pinned and the root carries `data-stuck`, which a consumer can style off too. A box that rests on the pin line is not pinned until the content scrolls under it.
- **Room for the shadow.** The shadow reaches about 1.25rem past the box on each side. A scroll container clips at its edges, so one that is no wider than the box needs that much padding. A box pins inside the container's padding, so the padding is also the room at the pinned edge.
- **The gap is transparent.** Nothing is painted outside the content. A painted band would show square corners around a rounded card over whatever scrolls beneath.
- **Constraint.** `position: sticky` needs the scroll container to be an ancestor with no `overflow: hidden` between the two. `SettingsLayouts.Root` qualifies; the box cannot fix a layout that does not.

- **Leaving the pin.** Turning `active` off while pinned drops the box back into its place at once. To move there smoothly first, `await handleRef.current.scrollToPlace()` and then turn `active` off. It resolves at once when the box is not pinned, and it jumps instead of animating under reduced motion. The scroll is `smoothScroll` from `@opal/utils`, which any other scroll-to can use with `findScrollParent`.

## StickyBox.Root

Wraps the region its items pin inside. An item pins at the scroll container's
edge plus its `inset`.

`position: sticky` holds only within the item's own parent, so that parent
must span the region:

```tsx
<StickyBox.Root>
  <Section gap={6}>
    …
    <StickyBox.Item stick="top" inset={4} active={folded} shadow>
      <ChecksCard />
    </StickyBox.Item>
    …
  </Section>
</StickyBox.Root>
```
