"use client";

import { useId, type ReactNode, type Ref } from "react";
import { useTranslations } from "next-intl";
import { Button, Card, Presence, Text } from "@opal/components";
import { Hoverable } from "@opal/core";
import { SvgEdit } from "@opal/icons";
import { Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";
import { cn } from "@opal/utils";

export interface DetailSectionSave {
  /** The section has unsaved changes. The footer shows only then. */
  dirty: boolean;
  busy: boolean;
  /** Save waits, as for an import in flight. */
  blocked?: boolean;
  /** The accessible name of Save, which says what it saves. */
  label: string;
  onSave: () => void;
  /** Discards the section's drafts, so the saved values show again. */
  onCancel: () => void;
}

export interface DetailSectionProps {
  /** The accessible name of the section. The fields say what it holds, so
   * it has no visible title. */
  title: string;
  children: ReactNode;
  /** The section's Cancel and Save, which show only while the section has
   * unsaved changes. */
  save?: DetailSectionSave;
  /** Right-aligned content of the footer row, such as an error. */
  footer?: ReactNode;
  /** A note at the start of the footer row, such as what a save does. On a
   * narrow window it wraps above the controls. */
  note?: ReactNode;
  /** The card, which takes focus when a page opens the section. */
  ref?: Ref<HTMLDivElement>;
}

/** The card frame of each section of a detail page, such as the cards of an
 * Overview and an integration's create and Configuration sections, so the
 * sections line up. */
export default function DetailSection({
  title,
  children,
  save,
  footer,
  note,
  ref,
}: DetailSectionProps) {
  const t = useTranslations("customize.detail");
  // A clean section has no footer row, so the card ends after its fields.
  const dirty = save?.dirty ?? false;
  return (
    <Card
      ref={ref}
      role="region"
      aria-label={title}
      tabIndex={ref ? -1 : undefined}
      padding={4}
      data-detail-section
    >
      <Section gap={4} alignItems="stretch" height="auto">
        {children}
      </Section>
      {/* The gap above the footer is its own padding, so it opens and
          closes with the footer. */}
      <Presence show={dirty || !!footer} from="below" grow appear={false}>
        <Section
          flexDirection="row"
          justifyContent={note ? "between" : "end"}
          alignItems="center"
          gap={2}
          height="auto"
          padding={[4, 0, 0, 0]}
          wrap
        >
          {note && (
            <Section alignItems="start" height="auto" grow={1} basis={16}>
              {note}
            </Section>
          )}
          <Section
            flexDirection="row"
            justifyContent="end"
            alignItems="center"
            gap={2}
            width="auto"
            height="auto"
            shrink={false}
          >
            {footer}
            {/* With no other footer content, Cancel and Save stay while the
                row closes, so they leave with it. */}
            {save && (dirty || !footer) && (
              <>
                <Button
                  prominence="secondary"
                  disabled={save.busy}
                  onClick={save.onCancel}
                >
                  {t("cancel")}
                </Button>
                <Button
                  disabled={save.busy || save.blocked}
                  aria-label={save.label}
                  onClick={save.onSave}
                >
                  {save.busy ? t("saving") : t("save")}
                </Button>
              </>
            )}
          </Section>
        </Section>
      </Presence>
    </Card>
  );
}

interface DetailSectionRowProps {
  label: string | RichStr;
  /** The pencil that shows on hover or focus of the row, at its end. */
  edit?: { label: string; onClick: () => void };
  children: ReactNode;
}

/** One labeled value in a section, with the label above the value. Every
 * row on an Overview uses it, so the cards and their pencils line up. */
export function DetailSectionRow({
  label,
  edit,
  children,
}: DetailSectionRowProps) {
  const group = useId();
  return (
    <Hoverable.Root group={group}>
      {/* Values start at the left edge: a short value, or the prompt of an
          empty one, does not stretch across the row. Fields fill it. */}
      <Section gap={1} alignItems="start" height="auto">
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          gap={2}
          height="auto"
        >
          <Text font="secondary-body" color="text-03">
            {label}
          </Text>
          {edit && (
            <Hoverable.Item group={group} variant="appear-on-hover">
              <Button
                size="sm"
                prominence="tertiary"
                icon={SvgEdit}
                tooltip={edit.label}
                tooltipSide="start"
                aria-label={edit.label}
                onClick={edit.onClick}
              />
            </Hoverable.Item>
          )}
        </Section>
        {children}
      </Section>
    </Hoverable.Root>
  );
}

interface DetailColumnsProps {
  /** The cards that a user edits in place. */
  main: ReactNode;
  /** The facts card beside them. */
  facts: ReactNode;
  /** The facts go under the main cards at each width, for facts with long
   * values. */
  stacked?: boolean;
}

/** The two columns of an Overview. Below the lg breakpoint, or when
 * `stacked`, the facts go under the main cards. */
export function DetailColumns({ main, facts, stacked }: DetailColumnsProps) {
  const basis = stacked ? "basis-full" : "basis-full lg:basis-0";
  return (
    <Section flexDirection="row" alignItems="start" gap={4} height="auto" wrap>
      <Section
        gap={4}
        alignItems="stretch"
        height="auto"
        grow={2}
        // No width of its own, so a one-line row in a card cuts its text.
        className={cn("min-w-0", basis)}
      >
        {main}
      </Section>
      <Section
        alignItems="stretch"
        height="auto"
        grow={1}
        className={cn("min-w-0", basis)}
      >
        {facts}
      </Section>
    </Section>
  );
}
