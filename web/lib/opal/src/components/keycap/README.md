# Keycap and KeyHints

**Import:** `import { Keycap, KeyHints, type KeyHint } from "@opal/components";`

`Keycap` is one keyboard key in a box: a `<kbd>` one text line tall, so a row of hints keeps the height of its text and the box centres on the label beside it. A word such as "Esc" makes a wider cap than a glyph such as "↑". The arrow keys "↑" and "↓" show a caret icon, centred on the cap, with the glyph kept for screen readers.

`KeyHints` is a row of shortcut hints: each hint's keys in keycaps, then what they do, with a dot between hints. A disabled hint stays in the row, dimmed with `Disabled`, so the row keeps its shape.

## Props

### `Keycap`

| Prop       | Type     | Default        | Description                         |
| ---------- | -------- | -------------- | ----------------------------------- |
| `children` | `string` | **(required)** | The key, e.g. `"Esc"`, `"↵"`, `"⌘"` |

### `KeyHints`

| Prop    | Type                 | Default        | Description         |
| ------- | -------------------- | -------------- | ------------------- |
| `hints` | `readonly KeyHint[]` | **(required)** | The hints, in order |

`KeyHint`: `keys` (the keys to press together, each in its own cap), `label` (what they do) and `disabled` (dims the hint).

## Usage

```tsx
import { Keycap, KeyHints } from "@opal/components";

<KeyHints
  hints={[
    { keys: ["Esc"], label: "Stop" },
    { keys: ["↑"], label: "Previous", disabled: !hasPrevious },
  ]}
/>

<Keycap>⌘</Keycap>
```
