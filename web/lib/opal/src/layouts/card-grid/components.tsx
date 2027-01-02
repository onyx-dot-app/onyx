import { spacingToRem } from "@opal/shared";
import type { Spacing } from "@opal/types";
import { cn } from "@opal/utils";

const columnsClassMap = {
  "one-to-two": "grid-cols-1 @xl/card-grid:grid-cols-2",
  "one-to-two-compact": "grid-cols-1 @[24rem]/card-grid:grid-cols-2",
  "two-to-three": "grid-cols-2 @[24rem]/card-grid:grid-cols-3",
  "two-to-four": "grid-cols-2 @[40rem]/card-grid:grid-cols-4",
  "one-to-three":
    "grid-cols-1 @[24rem]/card-grid:grid-cols-2 @[40rem]/card-grid:grid-cols-3",
} as const;

/**
 * A grid of cards, like the provider cards on the Language Models page. Its
 * column count grows with the grid's own width (a container query), not the
 * viewport's, so it fits any column; `columns` picks the steps.
 */
interface CardGridProps {
  children?: React.ReactNode;
  /** Space between the cards, as a spacing step (`N / 4` rem). @default 2 */
  gap?: Spacing;
  /** Space between the columns, as a spacing step, when it differs from
   * `gap`. @default gap */
  columnGap?: Spacing;
  /**
   * `"one-to-two"`: one column, two once the grid is 36rem wide.
   * `"one-to-two-compact"`: one column, two once the grid is 24rem wide, for
   * rows that stay readable at half that width.
   * `"two-to-three"`: two columns, three once the grid is 24rem wide, for
   * small tiles.
   * `"two-to-four"`: two columns, four once the grid is 40rem wide, for a
   * row of short figures.
   * `"one-to-three"`: one column, then two at 24rem and three at 40rem, for a
   * catalog of tiles. @default "one-to-two"
   */
  columns?: keyof typeof columnsClassMap;
  /** Every row as tall as the tallest, so cards line up across rows.
   * @default false */
  equalRows?: boolean;
}

function CardGrid({
  children,
  gap = 2,
  columnGap = gap,
  columns = "one-to-two",
  equalRows = false,
}: CardGridProps) {
  return (
    <div className="@container/card-grid w-full">
      <div
        className={cn(
          "grid",
          columnsClassMap[columns],
          equalRows && "auto-rows-fr"
        )}
        style={{
          rowGap: spacingToRem(gap),
          columnGap: spacingToRem(columnGap),
        }}
      >
        {children}
      </div>
    </div>
  );
}

export { CardGrid, type CardGridProps };
