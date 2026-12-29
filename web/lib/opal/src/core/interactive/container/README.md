# Interactive.Container

**Import:** `import { Interactive } from "@opal/core";` — use as `Interactive.Container`.

Structural container shared by both `Interactive.Stateless` and `Interactive.Stateful`. Provides consistent height, rounding, padding, and optional border. Renders a `<div>` by default, a `<button>` when `type` is provided, or a link when its parent passes `href`. A link with `download` is a plain `<a>`, so the router never prefetches or renders the file.

## Props

| Prop             | Type                              | Default    | Description                                      |
| ---------------- | --------------------------------- | ---------- | ------------------------------------------------ |
| `size`           | `SizeVariant`                     | `"lg"`     | Height preset (`2xs`–`lg`, `fit`)                |
| `rounding`       | `Rounding`                        | `3`        | Corner radius, `N / 4` rem (`0.5`–`5`, `"full"`) |
| `width`          | `WidthVariant`                    | —          | Width preset (`"auto"`, `"fit"`, `"full"`)       |
| `justifyContent` | `"center" \| "start"`             | `"center"` | Where the content sits along the row             |
| `border`         | `"none" \| "solid" \| "dashed"`   | `"none"`   | The line of a 1px border                         |
| `borderColor`    | `StatusColor \| "selected"`       | —          | The colour of the border. Unset, the surface gives it |
| `type`           | `"submit" \| "button" \| "reset"` | —          | When set, renders a `<button>` element           |

## Usage

```tsx
<Interactive.Stateless variant="default" prominence="primary">
  <Interactive.Container size="sm" rounding={2} border="solid">
    <span>Content</span>
  </Interactive.Container>
</Interactive.Stateless>
```
