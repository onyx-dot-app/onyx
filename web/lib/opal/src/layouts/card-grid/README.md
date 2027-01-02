# CardGrid

**Import:** `import { CardGrid } from "@opal/layouts";`

A grid of cards. By default it has one column, and two once the grid is at least `@xl` (36rem) wide; `columns="one-to-two-compact"` moves that step to 24rem, for rows that stay readable at half that width. `columns="two-to-three"` gives two columns, and three once the grid is 24rem wide. `columns="two-to-four"` gives two columns, and four once the grid is 40rem wide. `columns="one-to-three"` gives one column, two at 24rem and three at 40rem. The width is the grid's own (a container query), not the viewport's, so it works inside any column. Cards sit `0.5rem` apart by default; `gap` changes it.

```tsx
<CardGrid>
  <SelectCard>…</SelectCard>
  <SelectCard>…</SelectCard>
</CardGrid>
```

| Prop        | Type                                                                       | Default        | Description                                                                                                                                                                                                                                                              |
| ----------- | -------------------------------------------------------------------------- | -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `children`  | `ReactNode`                                                                | —              | The grid's cards                                                                                                                                                                                                                                                         |
| `gap`       | `Spacing`                                                                  | `2`            | Space between the cards, as a spacing step (`N / 4` rem)                                                                                                                                                                                                                 |
| `columnGap` | `Spacing`                                                                  | `gap`          | Space between the columns, as a spacing step, when it differs from `gap`, such as for rows with a control at their end                                                                                                                                                   |
| `columns`   | `"one-to-two" \| "one-to-two-compact" \| "two-to-three" \| "two-to-four" \| "one-to-three"` | `"one-to-two"` | `"one-to-two-compact"`: one column, two once the grid is 24rem wide. `"two-to-three"`: two columns, three once the grid is 24rem wide, for small tiles such as output thumbnails. `"two-to-four"`: two columns, four once the grid is 40rem wide, for a row of short figures. `"one-to-three"`: one to three columns (24rem and 40rem steps), for a catalog of tiles |
| `equalRows` | `boolean`                                                                  | `false`        | Makes every row as tall as the tallest, so cards line up across rows                                                                                                                                                                                                     |

Use it for a set of peer cards, such as the provider cards on Language Models and Decision Models, instead of a hand-rolled grid `div`.
