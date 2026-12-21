# InputSlider

A slider with the chosen value under its track. It is the only slider of the
app: do not build one from `@radix-ui/react-slider` or an
`<input type="range">`.

It has two variants:

- **Continuous:** a number anywhere in a range, such as a temperature from 0
  to 2 or a number from 0 to 10 with two decimal places. Pass `min`, `max` and
  `step`.
- **Discrete:** one of a few ordered values, such as 1, 2, 3 or small, medium,
  large. Pass `options`.

## Usage

```tsx
import { InputSlider } from "@opal/components";

// Continuous: the value shows under the thumb. Save when the drag ends
<InputSlider
  aria-label="Amount"
  value={amount}
  min={0}
  max={10}
  step={0.01}
  onValueChange={setAmount}
  onValueCommit={saveAmount}
/>

// Continuous, with names for places on the range
<InputSlider
  aria-label="Temperature"
  value={temperature}
  min={0}
  max={2}
  step={0.1}
  labels={["Deterministic", "Balanced", "Creative"]}
  onValueChange={setTemperature}
/>

// Discrete: one label under each stop
<InputSlider
  aria-label="Level"
  options={[
    { value: "start", label: "Start" },
    { value: "middle", label: "Middle" },
    { value: "full", label: "Full" },
  ]}
  value={level}
  onValueChange={setLevel}
/>
```

## Props

Both variants:

| Prop            | Type                | Default     | Description                                                                                              |
| --------------- | ------------------- | ----------- | -------------------------------------------------------------------------------------------------------- |
| `value`         | `number` or `T`     | —           | The value. The slider is controlled                                                                      |
| `onValueChange` | `(value) => void`   | —           | Called on each step of a drag or a key press                                                             |
| `onValueCommit` | `(value) => void`   | `undefined` | Called when a drag ends or a key changes the value. Save the value here, not in `onValueChange`          |
| `disabled`      | `boolean`           | `false`     | Blocks changes and applies muted styles. A disabled row (`InputHorizontal`/`InputVertical`) sets it too  |
| `tooltip`       | `string \| RichStr` | `undefined` | Shown on hover, in any state. A disabled row's `disabledTooltip` replaces it                             |
| `aria-label`    | `string`            | `undefined` | The thumb's accessible name. Give it in every case: the title of an input row does not name the thumb     |
| `hideLabels`    | `boolean`           | `false`     | No labels under the track, for a slider between two buttons or beside its own readout                    |

Continuous:

| Prop          | Type                        | Default               | Description                                                                             |
| ------------- | --------------------------- | --------------------- | --------------------------------------------------------------------------------------- |
| `min`, `max`  | `number`                    | —                     | The ends of the range                                                                   |
| `step`        | `number`                    | `1`                   | The distance between two values                                                         |
| `labels`      | `string[]`                  | The value alone       | Names for places on the range, spread evenly. The one nearest the value is highlighted  |
| `formatValue` | `(value: number) => string` | The decimals of `step` | The text of a number under the track, e.g. to add a unit                                |

Discrete:

| Prop      | Type                     | Description                                                                                                         |
| --------- | ------------------------ | ------------------------------------------------------------------------------------------------------------------- |
| `options` | `InputSliderOption<T>[]` | The values in order: `{ value, label, disabled?, tooltip? }`. The thumb skips a `disabled` option to the nearest one |

## Layout

The slider is 36px high and fills the width of its container: a 20px control
(an 8px track and a round 16px thumb, with 2px above and below the thumb) over
a 16px row of labels. With `hideLabels`, it is the 20px control alone.

A continuous slider shows its value alone, and the centre of the value is
always the centre of the thumb. At the two ends the value runs a few pixels
past the track, so give the slider that space. The ends of the range have no
labels, because the value would run into them.

A discrete slider shows one label under each stop. The first label starts at
the start of the track, the last label ends at its end, and the others are
centred on their stops. The label of the chosen option is darker, and the
colour change is animated. The labels do not wrap: give a slider with many
options enough width. The slider follows the direction of the nearest Radix
`DirectionProvider` (the app root has one), and is left-to-right without one.

## Visual States

| State    | Track                | Fill                 | Thumb                                 | Labels: chosen / others |
| -------- | -------------------- | -------------------- | ------------------------------------- | ----------------------- |
| Rest     | `background-tint-02` | `theme-primary-05`   | `background-neutral-light-00`         | `text-03` / `text-02`   |
| Hover    | `background-tint-03` | `theme-primary-04`   | The same                              | `text-03` / `text-02`   |
| Focus    | `background-tint-03` | `theme-primary-04`   | The same, with a 2px `border-03` ring | `text-03` / `text-02`   |
| Pressed  | `background-tint-03` | `theme-primary-06`   | The same                              | `text-03` / `text-02`   |
| Disabled | `background-tint-02` | `background-tint-04` | `background-tint-03`                  | `text-02` / `text-01`   |

The label of a `disabled` option is `text-01`. Hover and keyboard focus change
the fills by one step, as `InputSwitch` does. The colour changes are animated.

## Keyboard

The arrow keys change the value by one `step`, or by one option. Page Up and
Page Down change it by a larger step, and Home and End go to the two ends.
