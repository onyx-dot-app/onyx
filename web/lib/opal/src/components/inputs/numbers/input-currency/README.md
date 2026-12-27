# InputCurrency

**Import:** `import { InputCurrency } from "@opal/components";`

Segmented currency amount field on the shared `.opal-input` chrome. Mono segments read as one run, `$[whole].[fraction]`. The host locale sets the symbol, the side it sits on (`3,00 €`) and the decimal separator.

- Typing the locale decimal separator anywhere in the whole segment jumps to the fraction and splits the number at the caret: digits before it stay (an empty whole part becomes `0`, so `.5` reads `0.5`), digits after it move to the front of the fraction, clipped to the precision (`1|234` → `1.23`). With no fraction segment it does nothing. Arrows, Tab and Enter only move focus and fill nothing. The grouping separator (`,` in `1,200`) and other non-digits do nothing.
- Pasting reads the text as an amount, whichever segment has focus. Whitespace, grouping and the currency's symbol or code are dropped; the rest must be digits with at most one decimal separator:
  - one separator replaces both segments (`1.2` → `1.2`, `$1,234.56` → `1234.56`);
  - none inserts the digits into the focused segment at the caret;
  - anything else (`1.2.3`, `a1b2c3`, `-5`) is ignored.
- `precision` governs the fraction: typing past it is blocked.
- The whole segment always resolves: leading zeros trim as soon as focus leaves it (`0007` becomes `7`, `0000` becomes `0`).
- Arabic-Indic digits read as ASCII digits, and the number stays left to right on right-to-left pages. With no fraction segment (`precision={0}`, JPY), input stops at the decimal separator: pasting `12.50` gives `12`.
- Left/Right arrows cross segment edges, and Backspace in an empty fraction returns to the whole segment.
- Edits report through `onChange` as you type, so a form sees the amount at once. An empty field reports `null`.
- Inside a form, Enter tidies the display (`3.5` becomes `3.50`) and submits the form from either segment, like any text input. Outside a form, Enter steps from the whole segment to the fraction, like Tab.
- Blur also tidies the display.

```tsx
<InputCurrency value={rate} onChange={setRate} precision={6} />
<InputCurrency value={budget} onChange={setBudget} placeholder="No cost limit" suffix="USD" />
```

## Props

| Prop          | Type                              | Default                  | Description                                                                                                                                                                                                  |
| ------------- | --------------------------------- | ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `value`       | `number \| null`                  | —                        | The amount (required, controlled). Negative values render empty.                                                                                                                                             |
| `onChange`    | `(value: number \| null) => void` | —                        | Fires on each edit, `null` when cleared                                                                                                                                                                      |
| `currency`    | `CurrencyCode`                    | `"USD"`                  | ISO 4217 code. Sets the symbol, its side and the default decimals.                                                                                                                                           |
| `precision`   | `CurrencyPrecision`               | the currency's (USD `2`) | Most fraction digits; typing more is blocked. Clamped to an integer in [0, 15]; `"unlimited"` is 15. Amounts are JS numbers, which hold up to 15 significant digits exactly. `0` hides the fraction segment. |
| `placeholder` | `string \| RichStr`               | —                        | Shown over the empty field while it has no focus (`No cost limit`). Focus reveals the segments.                                                                                                              |
| `suffix`      | `string \| RichStr`               | —                        | Muted text at the end of the field (`USD`). Hidden under the placeholder.                                                                                                                                    |
| `error`       | `boolean`                         | `false`                  | Error chrome on the field                                                                                                                                                                                    |
| `disabled`    | `boolean`                         | `false`                  | Disabled chrome, segments inert                                                                                                                                                                              |
| `tooltip`     | `string \| RichStr`               | —                        | Shown on hover, in any state                                                                                                                                                                                 |
| `loading`     | `boolean`                         | `false`                  | Work behind the field is running, such as saving its value: a spinner shows at the field's end, before its own controls, and the field stays usable. Use it, not `disabled`, for a field's own short save    |
| `id`          | `string`                          | —                        | Applied to the whole segment for `<label htmlFor>`; the label then names it in place of "Whole amount"                                                                                                       |

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` also disables
the field, and its `disabledTooltip` replaces `tooltip` while disabled.

## Locale

Opal has no locale of its own. The host supplies `OpalStrings.inputCurrencyParts`, which the app's `OpalStringsBridge` builds with `getCurrencyParts(locale, currency)`. Without a provider, the field uses `en-US`.

The display keeps the currency's usual decimals and trims extra trailing zeros: with `precision={6}`, `3` shows `3.00` and `0.075` shows `0.075`.
