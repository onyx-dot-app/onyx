"use client";

import { useId, type ReactNode, type Ref } from "react";
import { useTranslations } from "next-intl";
import { Button, Card, Presence, Text } from "@opal/components";
import { Hoverable } from "@opal/core";
import { SvgEdit } from "@opal/icons";
import { Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";

export interface IntegrationSectionSave {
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

export interface IntegrationSectionProps {
  /** The accessible name of the section. The fields say what it holds, so
   * it has no visible title. */
  title: string;
  children: ReactNode;
  /** The section's Cancel and Save, which show only while the section has
   * unsaved changes. */
  save?: IntegrationSectionSave;
  /** Right-aligned content of the footer row, such as an error. */
  footer?: ReactNode;
  /** A note at the start of the footer row, such as what a save does. On a
   * narrow window it wraps above the controls. */
  note?: ReactNode;
  /** The card, which takes focus when a page opens the section. */
  ref?: Ref<HTMLDivElement>;
}

/** The card frame that every integration section uses on create, on
 * Configuration and on the Customize page, so the sections line up. */
export default function IntegrationSection({
  title,
  children,
  save,
  footer,
  note,
  ref,
}: IntegrationSectionProps) {
  const t = useTranslations("admin.integrations.detail.configuration");
  const addCopy = useTranslations("admin.integrations.add");
  // A clean section has no footer row, so the card ends after its fields.
  const dirty = save?.dirty ?? false;
  return (
    <Card
      ref={ref}
      role="region"
      aria-label={title}
      tabIndex={ref ? -1 : undefined}
      padding={4}
      // useOpenConfiguration scrolls this card into view under the sticky
      // page header.
      data-integration-section
      className="scroll-mt-[var(--settings-header-height,0px)]"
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
                  {addCopy("cancel")}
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

interface IntegrationSectionRowProps {
  label: string | RichStr;
  /** The pencil that shows on hover or focus of the row, at its end. */
  edit?: { label: string; onClick: () => void };
  children: ReactNode;
}

/** One labeled value in an integration section, with the label above the
 * value. Every row on the Overview uses it, so the cards and their pencils
 * line up. */
export function IntegrationSectionRow({
  label,
  edit,
  children,
}: IntegrationSectionRowProps) {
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

interface IntegrationColumnsProps {
  /** The cards that a user edits in place. */
  main: ReactNode;
  /** The facts card beside them. */
  facts: ReactNode;
}

/** The two columns of an integration's Overview. Below the lg breakpoint,
 * the facts go under the main cards. */
export function IntegrationColumns({ main, facts }: IntegrationColumnsProps) {
  return (
    <Section flexDirection="row" alignItems="start" gap={4} height="auto" wrap>
      <Section
        gap={4}
        alignItems="stretch"
        height="auto"
        grow={2}
        className="basis-full lg:basis-0"
      >
        {main}
      </Section>
      <Section
        alignItems="stretch"
        height="auto"
        grow={1}
        className="basis-full lg:basis-0"
      >
        {facts}
      </Section>
    </Section>
  );
}
