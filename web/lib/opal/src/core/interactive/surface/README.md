# Surface

**Import:** `import { Surface } from "@opal/core";`

The interactive surface primitive: the building block for a button, a link, a
row, a toggle, a card or a sidebar item. It applies the colours of its variant
through CSS data-attributes and merges onto a single child element via Radix
`Slot`.

Three props give the colour, as on `Button`:

- `variant`: the colour family.
- `prominence`: the strength of the colour at rest.
- `state`: the selection.

The variant decides which of `prominence` and `state` it has. A prop that has
no look for a variant does not compile.

| `variant`                                                                       | `prominence`                                                          | `state`                                         |
| ------------------------------------------------------------------------------- | --------------------------------------------------------------------- | ----------------------------------------------- |
| `default` (default), `action`, `danger`                                         | `primary` (default), `secondary`, `tertiary`, `internal`              | —                                               |
| `select-heavy`, `select-filter`                                                 | `primary`, `secondary`, `tertiary` (default)                          | `empty` (default), `filled`, `selected`         |
| `select-light`, `select-card`, `select-input`, `sidebar-heavy`, `sidebar-light` | —                                                                     | `empty` (default), `filled`, `selected`         |

A surface with a `state` must name its variant.

## Props

| Prop          | Type                            | Default     | Description                                                                                                                                                                                                      |
| ------------- | ------------------------------- | ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `variant`     | see the table above             | `"default"` | Colour family                                                                                                                                                                                                    |
| `prominence`  | see the table above             | per variant | Strength of the colour at rest                                                                                                                                                                                   |
| `state`       | see the table above             | `"empty"`   | Current value state, for a `select-*` or `sidebar-*` variant                                                                                                                                                     |
| `interaction` | `"rest" \| "hover" \| "active"` | `"rest"`    | JS-controlled interaction override                                                                                                                                                                               |
| `group`       | `string`                        | —           | Tailwind group class for `group-hover:*`                                                                                                                                                                         |
| `disabled`    | `boolean`                       | `false`     | Disables the element                                                                                                                                                                                             |
| `passive`     | `boolean`                       | —           | Keeps the resting colours but drops the hover, focus and pressed states. Without a value, a surface with no `onClick`, `href` or `type` is passive. `false` keeps the states when another control owns the click. |
| `type`        | `"submit" \| "button" \| "reset"` | —         | HTML button type                                                                                                                                                                                                 |
| `form`        | `string`                        | —           | The form that a submit button belongs to                                                                                                                                                                         |
| `href`        | `string`                        | —           | URL for link behavior                                                                                                                                                                                            |
| `target`      | `string`                        | —           | Link target (e.g. `"_blank"`)                                                                                                                                                                                    |
| `download`    | `string \| true`                | —           | Saves the `href` target as a file: a file name, or `true` for the server's name                                                                                                                                  |

## Variants

- **`default`**, **`action`**, **`danger`**: neutral, blue and red. `prominence`
  goes from filled (`primary`) to the quietest, text only (`internal`).
- **`select-heavy`**: tinted selected background (`action-selection-01`). For
  list rows, model pickers and buttons. `primary` rests on `background-tint-00`,
  `secondary` on `background-tint-01`, and `tertiary` is transparent.
- **`select-filter`**: empty and filled rest on tint-01 (tint-00 with
  `secondary`, for a filter on a tinted surface). Selected uses inverted
  backgrounds and inverted text.
- **`select-light`**: transparent selected background. For inline toggles.
- **`select-card`**: like `select-heavy`, but the filled state has a visible
  background (`background-tint-00`) with neutral foreground. For larger
  surfaces (cards).
- **`select-input`**: rests at `background-neutral-00` (matches the input bar).
  Hover and active show `neutral-03`.
- **`sidebar-heavy`**: sidebar navigation, muted when unselected and bold when
  selected.
- **`sidebar-light`**: sidebar navigation, uniformly muted across all states.

Prominence affects only the at-rest empty and filled backgrounds of a
`select-*` variant. Hover, active, selected and disabled stay the variant's own.

## State attribute

Uses `data-interactive-state` (not `data-state`) to avoid conflicts with Radix
UI, which injects its own `data-state` on trigger elements. A variant with no
`state` has no such attribute.

## CSS custom properties

Sets `--interactive-foreground` and `--interactive-foreground-icon` per
variant, prominence and state. Descendants opt in via:

- `.interactive-foreground`: text color
- `.interactive-foreground-icon`: icon color

In the `empty` state, icon color (`--text-03`) is intentionally lighter than
text color (`--text-04`).

The rules live in `plain.css` (the variants with no state) and `select.css`
(the `select-*` and `sidebar-*` variants).

## Usage

```tsx
import { Interactive, Surface } from "@opal/core";

<Surface variant="default" prominence="primary" onClick={handleClick}>
  <Interactive.Container border="solid">
    <span className="interactive-foreground">Click me</span>
  </Interactive.Container>
</Surface>;

<Surface variant="select-heavy" state="selected" onClick={toggle}>
  <Interactive.Container>
    <span className="interactive-foreground">Selected item</span>
  </Interactive.Container>
</Surface>;
```
