# CometEdge

**Import:** `import { CometEdge } from "@opal/components";`

A comet that travels the border of its child, for a card that waits on the
user (an approval, a question). The head is the brightest point, and its tail
fades out behind it.

It adds no wrapper: it puts an SVG inside its one child. The comet is a dash
on a `rect` with `pathLength={100}`, so it moves at the same speed along every
side. Its trail is 12 dashes behind the head, each fainter than the one before
it. The `rect` takes the child's own rounding (`border-top-left-radius`).

## Props

| Prop       | Type           | Default | Description                                                       |
| ---------- | -------------- | ------- | ----------------------------------------------------------------- |
| `active`   | `boolean`      | `true`  | The comet travels while true, and fades out when false            |
| `children` | `ReactElement` | —       | One element with rounded corners that takes children              |

## Rules

- The child must not scroll: the SVG would move with the content. Put the
  comet on the element around the scrolling one.
- The child must take `className` and `children`: the comet adds a class and
  appends its SVG.
- Reduced motion stops the comet where it starts.

## Usage

```tsx
import { CometEdge } from "@opal/components";

<CometEdge active={waiting}>
  <div className="rounded-12">
    <div className="max-h-[45dvh] overflow-y-auto">…</div>
  </div>
</CometEdge>;
```
