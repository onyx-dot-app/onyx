# Border

**Import:** `import { Border } from "@opal/core";`

Gives its one child a border. It adds no element: the border attributes merge
onto the child, as the `Interactive` parts do. It is the one owner of the border
line and the border colours in Opal. A component with a frame (a card, a row, a
panel) renders through it and does not write border rules of its own.

It does not cover inputs, focus rings, dividers or table rules. An input's
border is interaction state, a focus ring is an outline, and a divider is a
line between two things.

## Props

| Prop          | Type                              | Default     | Description                                           |
| ------------- | --------------------------------- | ----------- | ----------------------------------------------------- |
| `border`      | `"none" \| "solid" \| "dashed"`   | `"solid"`   | The line of the border                                |
| `borderColor` | `StatusColor \| "selected"`       | —           | The colour of the border. Unset, the child keeps its own |
| `rounding`    | `Rounding`                        | —           | Corner radius. Unset, the child keeps its own radius  |
| `ref`         | `Ref<HTMLElement>`                | —           | Ref forwarded to the child                            |
| `children`    | `ReactElement`                    | —           | The one element that gets the border                  |

## Behaviour

- The child must be the element that has the surface (the background and the
  corners), so that the border follows its corners.
- `border="none"` removes the border. The colour then has no effect.
- A style on the child wins over `rounding`.
- `borderAttributes(border, borderColor)` returns the same attributes for a
  component that picks its own element at run time and cannot have a wrapper.
- Other props go on to the child, so an `Interactive` part can have a `Border`
  as its child.
- Each rule is one attribute selector. A component's own rule (a class with an
  attribute) wins over it, for example a border colour that follows the
  interactive foreground.

## Usage

```tsx
import { Border } from "@opal/core";

<Border borderColor="default">
  <div className="opal-panel">…</div>
</Border>;

// A row that failed
<Border borderColor="error" rounding={2}>
  <div className="opal-row">…</div>
</Border>;

// A place for something that is not there yet
<Border border="dashed">
  <div className="opal-panel">…</div>
</Border>;
```
