# CometEdge

**Import:** `import { CometEdge } from "@opal/components";`

A comet that travels the border of its child, for a card that waits on the
user (an approval, a question). The head is the brightest point, and its tail
fades out behind it.

It adds no wrapper: it puts a canvas inside its one child. Each frame draws the
trail behind the head in 1px steps, each fainter than the one before it, so the
trail fades continuously and follows the corners. The head moves the same
distance per second on every side. The comet takes the child's own rounding
(`border-top-left-radius`) and its colour from the canvas's CSS `color`
(`status-info-05`). An SVG or CSS stroke has one colour along its length, so it
cannot draw this fade without visible steps.

## Props

| Prop       | Type           | Default | Description                                                       |
| ---------- | -------------- | ------- | ----------------------------------------------------------------- |
| `active`   | `boolean`      | `true`  | The comet travels while true, and fades out when false            |
| `children` | `ReactElement` | —       | One element with rounded corners that takes children              |

## Rules

- The child must not scroll: the canvas would move with the content. Put the
  comet on the element around the scrolling one.
- The child must take `className` and `children`: the comet adds a class and
  appends its canvas.
- Reduced motion draws the comet once, at rest. The loop runs only while
  `active`.

## Usage

```tsx
import { CometEdge } from "@opal/components";

<CometEdge active={waiting}>
  <div className="rounded-12">
    <div className="max-h-[45dvh] overflow-y-auto">…</div>
  </div>
</CometEdge>;
```
