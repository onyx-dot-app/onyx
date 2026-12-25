"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { Hoverable } from "@opal/core";
import { SvgPlus } from "@opal/icons";
import { Section } from "@opal/layouts";
import type {
  Placement,
  PlacementSection,
  PlacementSource,
} from "@/lib/customize/placement";
import { isFixtureId } from "@/lib/dev/fixtureIds";

/** The hover group of a catalog card, which reveals its control's "+". */
export function catalogHoverGroup(id: string): string {
  return `catalog-${id}`;
}

/** The words of a source, as a row line and a page say it. A marketplace
 * reads as its repository. */
export function useSourceText(): (source: PlacementSource) => string {
  const t = useTranslations("customize.catalog.placement.source");
  return (source) =>
    source.kind === "marketplace"
      ? t(source.kind, { name: source.repository ?? source.name })
      : source.kind === "sharedBy"
        ? t(source.kind, { name: source.name })
        : t(source.kind);
}

/** The heading a row sits under: its section on the main page, Active or
 * Not active on the Your page, its marketplace on the pages of From your
 * marketplaces, or none in a search's flat list. */
export type RowHeading =
  | PlacementSection
  | "active"
  | "notActive"
  | "marketplace"
  | null;

/** The row line of a placed item: `prefix` (such as a plugin's contents),
 * its source, then the states that matter, such as "From your
 * organization · Required". Nothing repeats the heading the row sits under:
 * the organization's or Onyx's source under its own section, a marketplace
 * under its name, Off and Not pinned under Not active. Undefined when nothing is left. */
export function usePlacementLine(): (
  placement: Placement,
  heading: RowHeading,
  prefix?: string
) => string | undefined {
  const t = useTranslations("customize.catalog.placement");
  const stateCopy = useTranslations("customize.catalog.state");
  const statusCopy = useTranslations("customize.detail.status");
  const words = useSourceText();
  return (placement, heading, prefix) => {
    const { source } = placement;
    const repeatsHeading =
      (heading === "organization" && source.kind === "organization") ||
      (heading === "onyx" && source.kind === "onyx") ||
      (heading === "marketplace" && source.kind === "marketplace");
    const parts = [
      ...(prefix ? [prefix] : []),
      ...(repeatsHeading ? [] : [words(source)]),
      ...placement.notes
        .filter(
          (note) =>
            !(
              heading === "notActive" &&
              (note.kind === "off" || note.kind === "notPinned")
            )
        )
        .map((note) =>
          note.kind === "needs"
            ? t("notes.needs", {
                count: note.names.length,
                name: note.names[0] ?? "",
              })
            : note.kind === "required" || note.kind === "alwaysOn"
              ? stateCopy(note.kind)
              : note.kind === "hasErrors"
                ? statusCopy("invalid")
                : t(`notes.${note.kind}`)
        ),
    ];
    return parts.length === 0
      ? undefined
      : parts.reduce((start, end) => t("join", { start, end }));
  };
}

interface RowControlProps {
  /** The row's id, as on its card: the hover group of its "+". */
  id: string;
  /** The item's name, for the controls' accessible names. */
  name: string;
  /** Integrations connect; skills and plugins enable; agents pin. */
  verb: "enable" | "connect" | "pin";
  placement: Placement;
  onPrimary?: () => void;
  /** The "…" menu with every other action, even a single one. */
  menu?: ReactNode;
  disabled?: boolean;
}

/** A row's controls: the one action the user must take, then "…". In the
 * From sections Enable, Connect and Pin are a "+" that shows on hover or focus.
 * In Your … a row has one control: the action that needs the user ("+",
 * Reconnect or Finish setup) in place of "…", whose actions stay on the
 * item's page; else "…". Reconnect and Finish setup are labeled. A row with
 * no actions has none. Local examples are read-only, so their actions are
 * off. */
export function RowControl({
  id,
  name,
  verb,
  placement,
  onPrimary,
  menu,
  disabled,
}: RowControlProps) {
  const t = useTranslations("customize.catalog.placement.actions");
  const { primary } = placement;
  const actionOff = disabled || isFixtureId(id);
  const plus =
    primary === "enable" || primary === "connect" || primary === "pin";
  const plusLabel =
    verb === "connect"
      ? t("connect", { name })
      : verb === "pin"
        ? t("pinName", { name })
        : t("enableName", { name });
  const plusButton = plus && onPrimary && (
    <Button
      size="sm"
      prominence="tertiary"
      icon={SvgPlus}
      aria-label={plusLabel}
      tooltip={plusLabel}
      disabled={actionOff}
      onClick={onPrimary}
    />
  );
  const labeled =
    !!onPrimary && (primary === "reconnect" || primary === "finishSetup");
  const yours = placement.section === "yours";
  const actionTakesMenuPlace = !!onPrimary && yours && primary !== null;
  if (!onPrimary && !menu) return null;
  return (
    <Section
      flexDirection="row"
      justifyContent="end"
      alignItems="center"
      width="auto"
      height="auto"
      gap={0.5}
    >
      {plusButton &&
        (yours ? (
          plusButton
        ) : (
          <Hoverable.Item
            group={catalogHoverGroup(id)}
            variant="appear-on-hover"
          >
            {plusButton}
          </Hoverable.Item>
        ))}
      {labeled && (
        <Button
          size="sm"
          prominence="secondary"
          disabled={actionOff}
          onClick={onPrimary}
        >
          {t(primary)}
        </Button>
      )}
      {!actionTakesMenuPlace && menu}
    </Section>
  );
}
