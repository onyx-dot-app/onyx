"use client";

import { type BadgeProps, IconContainer, SelectCard } from "@opal/components";
import { SvgArrowRight } from "@opal/icons";
import { CardGrid, ContentAction, Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";

export interface Choice<T extends string> {
  value: T;
  title: string | RichStr;
  description?: string | RichStr;
  icon?: IconFunctionComponent;
  badge?: BadgeProps;
}

interface ChoiceListProps<T extends string> {
  choices: Choice<T>[];
  /** The stored answer, shown selected. */
  selected?: T | null;
  /** "grid": two columns on wide screens, for longer lists. */
  layout?: "list" | "grid";
  disabled?: boolean;
  /** Draws icons at full line height, for logos. */
  enlargedIcons?: boolean;
  onPick: (value: T) => void;
}

/** One tap answers: each choice is a card. */
export default function ChoiceList<T extends string>({
  choices,
  selected = null,
  layout = "list",
  disabled = false,
  enlargedIcons = false,
  onPick,
}: ChoiceListProps<T>) {
  const cards = choices.map((choice) => (
    <SelectCard
      key={choice.value}
      state={choice.value === selected ? "selected" : "empty"}
      padding={layout === "grid" ? 3 : 2}
      rounding={4}
      disabled={disabled}
      role="button"
      aria-pressed={choice.value === selected}
      onClick={() => onPick(choice.value)}
    >
      <ContentAction
        font="main-ui-action"
        icon={choice.icon}
        enlargedIcon={enlargedIcons}
        badge={choice.badge}
        title={choice.title}
        description={choice.description}
        padding={layout === "grid" ? 0 : 1}
        rightChildren={
          layout === "list" && (
            <IconContainer size="secondary" icon={SvgArrowRight} />
          )
        }
      />
    </SelectCard>
  ));

  return layout === "grid" ? (
    <CardGrid>{cards}</CardGrid>
  ) : (
    <Section alignItems="stretch" gap={2} height="fit">
      {cards}
    </Section>
  );
}
