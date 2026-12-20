# InputSlider

A slider for one number in a range, with hover, focus and disabled states. It
is the only slider of the app: do not build one from `@radix-ui/react-slider`
or an `<input type="range">`.

## Usage

```tsx
import { InputSlider } from "@opal/components";

// The value follows the drag, and saves when the drag ends
<InputSlider
  value={temperature}
  min={0}
  max={2}
  step={0.1}
  onValueChange={setTemperature}
  onValueCommit={saveTemperature}
/>

// In a dense popover row
<InputSlider size="sm" value={stop} min={0} max={4} onValueChange={setStop} />

// With no visible label
<InputSlider aria-label="Zoom" value={zoom} min={1} max={3} step={0.05} onValueChange={setZoom} />
```

## Props

| Prop            | Type                      | Default     | Description                                                                                             |
| --------------- | ------------------------- | ----------- | ------------------------------------------------------------------------------------------------------- |
| `value`         | `number`                  | —           | The value. The slider is controlled.                                                                    |
| `min`           | `number`                  | —           | The lowest value.                                                                                       |
| `max`           | `number`                  | —           | The highest value.                                                                                      |
| `step`          | `number`                  | `1`         | The distance between two values.                                                                        |
| `size`          | `"sm" \| "md"`            | `"md"`      | The height of the control: 28px (`md`) or 16px (`sm`). The track and the thumb do not change.           |
| `disabled`      | `boolean`                 | `false`     | Blocks changes and applies muted styles. A disabled row (`InputHorizontal`/`InputVertical`) sets it too. |
| `tooltip`       | `string \| RichStr`       | `undefined` | Shown on hover, in any state. A disabled row's `disabledTooltip` replaces it.                           |
| `aria-label`    | `string`                  | `undefined` | The thumb's accessible name, for a slider with no visible label.                                        |
| `onValueChange` | `(value: number) => void` | —           | Called on each step of a drag or a key press.                                                           |
| `onValueCommit` | `(value: number) => void` | `undefined` | Called when a drag ends or a key changes the value. Save the value here, not in `onValueChange`.        |

## Layout

The slider fills the width of its container. The track is 6px high and the
thumb is 12px wide, centred in the control's height. In right-to-left text the
slider follows the direction of the page.

## Visual States

| State    | Track                | Fill                    | Thumb                         |
| -------- | -------------------- | ----------------------- | ----------------------------- |
| Rest     | `background-tint-02` | `theme-primary-05`      | `background-neutral-light-00` |
| Hover    | `background-tint-03` | `theme-primary-05`      | `background-neutral-light-00` |
| Focus    | `background-tint-03` | `theme-primary-05`      | A `border-04` ring            |
| Disabled | `background-tint-02` | `background-neutral-04` | `background-neutral-03`       |

## Keyboard

The arrow keys change the value by one `step`. Page Up and Page Down change it
by a larger step, and Home and End go to `min` and `max`.
