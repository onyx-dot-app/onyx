"use client";

import type { ReactNode } from "react";
import { Card } from "@opal/components";
import { Section } from "@opal/layouts/general/components";
import { cn } from "@opal/utils";

interface SplitCardProps {
  /** The narrow pane at the start, such as a list of files. */
  aside: ReactNode;
  /** The wide pane, such as a viewer of the selected item. */
  children: ReactNode;
  /** Minimum height of the card, in rem. */
  minHeight?: number;
  /** Fill the parent's height, with each pane scrolling on its own. */
  fill?: boolean;
}

/** A bordered card in two panes: a narrow aside beside a wide main pane,
 * stacked on small screens. */
function SplitCard({ aside, children, minHeight, fill }: SplitCardProps) {
  const scroll = fill ? "min-h-0 overflow-y-auto" : "";
  return (
    <Card
      border="solid"
      rounding={4}
      padding={0}
      height={fill ? "full" : "fit"}
    >
      <Section
        flexDirection="row"
        alignItems="stretch"
        height={fill ? "full" : "auto"}
        gap={0}
        minHeight={minHeight}
        className="max-sm:flex-col"
      >
        <Section
          justifyContent="between"
          alignItems="stretch"
          width="auto"
          height="auto"
          gap={1}
          padding={1}
          className={cn(
            "basis-40 min-w-0 shrink-0 border-e border-border-01 max-sm:max-h-40 max-sm:basis-auto max-sm:overflow-y-auto max-sm:border-e-0 max-sm:border-b",
            scroll
          )}
        >
          {aside}
        </Section>
        <Section
          justifyContent="start"
          alignItems="stretch"
          height="auto"
          gap={2}
          padding={2}
          grow={1}
          className={cn("min-w-0", scroll)}
        >
          {children}
        </Section>
      </Section>
    </Card>
  );
}

export { SplitCard, type SplitCardProps };
