# Button

**Import:** `import { Button, type ButtonProps } from "@opal/components";`

A single component that handles both labeled buttons and icon-only buttons. Built on `Interactive.Stateless` > `Interactive.Container`.

## Architecture

```
Interactive.Stateless          <- variant, prominence, interaction, disabled, href, onClick
  └─ Interactive.Container     <- height, rounding, padding (from `size`), border (auto for secondary)
       └─ div.opal-button.interactive-foreground
            ├─ div > Icon?       (interactive-foreground-icon)
            ├─ <span>?           .opal-button-label
            └─ div > RightIcon?  (interactive-foreground-icon)
```

- **Colors are not in the Button.** `Interactive.Stateless` sets `background-color`, `--interactive-foreground`, and `--interactive-foreground-icon` per variant/prominence/state. Descendants opt in via the `.interactive-foreground` and `.interactive-foreground-icon` utility classes.
- **Icon-only buttons render as squares** because `Interactive.Container` enforces `min-width >= height`.
- **Border is automatic for `prominence="secondary"`.** The Container receives `border={prominence === "secondary"}` internally.
- **A label change animates.** When the label text changes, the old text fades out, the width adjusts to the new text, then the new text fades in (60ms each). Until the new text starts to fade in, the button is `aria-disabled` and ignores clicks, so it never runs an action its label does not show yet. Assistive tech announces the button as unavailable, and Playwright's actionability checks wait until it is enabled. Labels that never change cost nothing. With reduced motion, or without layout (a hidden button, tests), the text changes at once.

## Props

| Prop                 | Type                                                   | Default     | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| -------------------- | ------------------------------------------------------ | ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `variant`            | `"default" \| "action" \| "danger" \| "none"`          | `"default"` | Color variant                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `prominence`         | `"primary" \| "secondary" \| "tertiary" \| "internal"` | `"primary"` | Color prominence                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `interaction`        | `"rest" \| "hover" \| "active"`                        | auto        | JS-controlled interaction override. Unset, it is `"hover"` while the button is an open popup trigger: `aria-haspopup` present (Radix Popover, Dropdown and Dialog triggers and the Opal `Dropdown.Trigger` set it) together with `data-state="open"` or `aria-expanded="true"`. A Collapsible or disclosure toggle sets the open state without `aria-haspopup` and keeps its rest look. An open `secondary` trigger keeps its rest fill with a `border-05` outline and `text-04` label instead; an `interaction` that the caller sets replaces that outline |
| `icon`               | `IconFunctionComponent`                                | —           | Left icon                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `children`           | `string`                                               | —           | Label text. Omit for icon-only buttons                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `rightIcon`          | `IconFunctionComponent`                                | —           | Right icon                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `responsiveHideText` | `boolean`                                              | `false`     | Hides label on small screens                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `size`               | `SizeVariant`                                          | `"lg"`      | Size preset                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `type`               | `"submit" \| "button" \| "reset"`                      | `"button"`  | HTML button type                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `form`               | `string`                                               | —           | ID of the form to submit or reset when the button sits outside it                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `width`              | `WidthVariant`                                         | —           | Width preset                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `tooltip`            | `string \| RichStr`                                    | —           | Tooltip text                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| `tooltipSide`        | `TooltipSide`                                          | `"top"`     | Tooltip placement                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `disabled`           | `boolean`                                              | `false`     | Disables the button                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `href`               | `string`                                               | —           | URL; renders as a link. Disabled, it renders a disabled `<button>` with no URL                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `download`           | `string \| true`                                       | —           | Requires `href`. Saves the target as a file: a file name, or `true` for the server's name. Renders a plain `<a download>` that the router never prefetches                                                                                                                                                                                                                                                                                                                                     |

## Usage

```tsx
import { Button } from "@opal/components";
import { SvgPlus, SvgArrowRight } from "@opal/icons";

// Primary button with label
<Button variant="default" onClick={handleClick}>Save changes</Button>

// Icon-only button (renders as a square)
<Button icon={SvgPlus} prominence="tertiary" size="sm" />

// Secondary button (auto border)
<Button rightIcon={SvgArrowRight} prominence="secondary">Continue</Button>

// Popup trigger (aria-haspopup): a secondary trigger keeps a border-05 outline while open
<Popover.Trigger asChild>
  <Button icon={SvgFilter} prominence="tertiary" />
</Popover.Trigger>

// Download link: one <a download> with the button's look (no wrapping <a>)
<Button href={fileUrl} download={fileName} icon={SvgDownload} prominence="tertiary" aria-label="Download" />

// Interaction override
<Button icon={SvgFilter} prominence="tertiary" interaction={isOpen ? "hover" : "rest"} />
```
