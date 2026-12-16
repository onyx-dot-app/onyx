"use client";

import { createContext, useContext, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  CopyButton,
  InputTextArea,
  Text,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import { Section } from "@opal/layouts";
import { SvgArrowLeft, SvgEdit } from "@opal/icons";
import type { Route } from "next";
import { useNavigation } from "@opal/navigation";
import { isRichNodes } from "@opal/utils";
import type { RichNodes, RichStr } from "@opal/types";

interface BackLinkProps<T extends string> {
  to: Route<T>;
  label: string | RichStr;
}

/** Whether the user can leave the page, which a `BackLink` under it asks
 * before it opens. False keeps the user on the page, as while a save runs. */
export const CanLeaveContext = createContext<(() => boolean) | undefined>(
  undefined
);

export function BackLink<T extends string>({ to, label }: BackLinkProps<T>) {
  const link = useNavigation().linkTo(to);
  const canLeave = useContext(CanLeaveContext);
  return (
    <Button
      prominence="tertiary"
      icon={SvgArrowLeft}
      href={link.href}
      onClick={(event) => {
        if (canLeave?.() === false) event.preventDefault();
        else link.onClick(event);
      }}
    >
      {label}
    </Button>
  );
}

export interface DetailFact {
  label: string | RichStr;
  value: string | RichStr | RichNodes;
  mono?: boolean;
  oneLine?: boolean;
  /** Text a small copy button copies, shown on hover of the row. */
  copy?: { text: string; label: string };
}

interface FactsCardProps {
  /** A false or null entry is a fact that does not apply. */
  facts: (DetailFact | false | null)[];
  footer?: ReactNode;
  /** Each label above its value with no card, so a value has the full
   * width. Without it, a gray card with label and value side by side. */
  stacked?: boolean;
}

/** The facts of an item: label, then value. */
export function FactsCard({ facts, footer, stacked = false }: FactsCardProps) {
  const rows = (
    <Section gap={4} alignItems="stretch" height="auto">
      {facts
        .filter((fact): fact is DetailFact => Boolean(fact))
        .map((fact, index) => {
          const font = fact.mono ? "main-ui-mono" : "main-ui-body";
          const value =
            fact.oneLine && !isRichNodes(fact.value) ? (
              <Text
                as="p"
                font={font}
                color="text-04"
                maxLines={1}
                overflowTooltip
              >
                {fact.value}
              </Text>
            ) : (
              <Text as="p" font={font} color="text-04">
                {fact.value}
              </Text>
            );
          return (
            <Hoverable.Root key={index} group={`fact-${index}`}>
              <Section
                flexDirection={stacked ? "column" : "row"}
                alignItems={stacked ? "stretch" : "start"}
                height="auto"
                gap={stacked ? 0.5 : 4}
              >
                <Section
                  alignItems="start"
                  height="auto"
                  {...(!stacked && { grow: 1, basis: 0 })}
                >
                  <Text
                    as="p"
                    font={stacked ? "secondary-body" : "main-ui-body"}
                    color="text-03"
                  >
                    {fact.label}
                  </Text>
                </Section>
                <Section
                  alignItems="stretch"
                  height="auto"
                  {...(!stacked && { grow: 1, basis: 0 })}
                  className="min-w-0 [overflow-wrap:anywhere]"
                >
                  {fact.copy ? (
                    <Section
                      flexDirection="row"
                      justifyContent="start"
                      alignItems="center"
                      height="auto"
                      gap={0.5}
                    >
                      {value}
                      <Hoverable.Item
                        group={`fact-${index}`}
                        variant="appear-on-hover"
                      >
                        <CopyButton
                          size="sm"
                          aria-label={fact.copy.label}
                          tooltip={fact.copy.label}
                          getCopyText={() => fact.copy?.text ?? ""}
                        />
                      </Hoverable.Item>
                    </Section>
                  ) : (
                    value
                  )}
                </Section>
              </Section>
            </Hoverable.Root>
          );
        })}
      {footer}
    </Section>
  );
  if (stacked) return rows;
  return (
    <Card padding={4} rounding={4} border="solid" color="background-tint-01">
      {rows}
    </Card>
  );
}

export interface DetailDescriptionEdit {
  /** Stored value to start editing from. Defaults to `text`. */
  value?: string | null;
  placeholder: string;
  onSave: (next: string | null) => Promise<void>;
}

interface DetailOverviewProps {
  /** The text beside the facts, labeled "Description" unless `label` names
   * it. An empty text shows that there is no description. Omit when the
   * page header already shows the description. */
  description?: {
    text: string | null;
    label?: string | RichStr;
    edit?: DetailDescriptionEdit;
  };
  facts: FactsCardProps["facts"];
  footer?: ReactNode;
  stackedFacts?: boolean;
  /** Sections under the description, in the wide column. */
  children?: ReactNode;
}

export function DetailOverview({
  description,
  facts,
  footer,
  stackedFacts,
  children,
}: DetailOverviewProps) {
  const t = useTranslations("customize.detail");
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);

  const edit = description?.edit;
  const storedValue =
    (edit && edit.value !== undefined ? edit.value : description?.text) ?? "";
  const initialNormalized = storedValue.trim() || null;
  const nextNormalized = draft.trim() || null;
  const dirty = nextNormalized !== initialNormalized;

  function startEdit() {
    setDraft(storedValue);
    setEditing(true);
  }

  function cancelEdit() {
    if (saving) return;
    setEditing(false);
  }

  async function saveEdit() {
    if (!edit || saving || !dirty) return;
    setSaving(true);
    try {
      await edit.onSave(nextNormalized);
      setEditing(false);
    } catch {
      // Caller reports the error; keep the editor open so the draft is preserved.
    } finally {
      setSaving(false);
    }
  }

  const label = description?.label ?? t("description");

  return (
    <Section flexDirection="row" alignItems="start" height="auto" gap={6} wrap>
      {(description !== undefined || children) && (
        <Section gap={6} alignItems="stretch" height="auto" grow={3} basis={20}>
          {description !== undefined && (
            <Section gap={1} alignItems="stretch" height="auto">
              <Section
                flexDirection="row"
                justifyContent="between"
                alignItems="center"
                height="auto"
              >
                <Text as="p" font="secondary-body" color="text-03">
                  {label}
                </Text>
                {edit && !editing && (
                  <Button
                    size="sm"
                    prominence="tertiary"
                    icon={SvgEdit}
                    onClick={startEdit}
                  >
                    {initialNormalized
                      ? t("editDescription")
                      : t("addDescription")}
                  </Button>
                )}
              </Section>
              {editing && edit ? (
                <Section gap={2} alignItems="stretch" height="auto">
                  <InputTextArea
                    aria-label={
                      typeof label === "string" ? label : t("description")
                    }
                    placeholder={edit.placeholder}
                    value={draft}
                    rows={3}
                    maxRows={8}
                    autoResize
                    variant={saving ? "disabled" : "primary"}
                    onChange={(event) => setDraft(event.target.value)}
                    onKeyDown={(event) => {
                      if (
                        (event.metaKey || event.ctrlKey) &&
                        event.key === "Enter"
                      ) {
                        event.preventDefault();
                        void saveEdit();
                      } else if (event.key === "Escape") {
                        event.preventDefault();
                        cancelEdit();
                      }
                    }}
                  />
                  <Section
                    flexDirection="row"
                    justifyContent="end"
                    gap={2}
                    height="auto"
                  >
                    <Button
                      size="sm"
                      prominence="secondary"
                      disabled={saving}
                      onClick={cancelEdit}
                    >
                      {t("cancel")}
                    </Button>
                    <Button
                      size="sm"
                      disabled={saving || !dirty}
                      onClick={() => void saveEdit()}
                    >
                      {saving ? t("saving") : t("save")}
                    </Button>
                  </Section>
                </Section>
              ) : (
                <Text as="p" font="main-content-body" color="text-04">
                  {description.text || t("noDescription")}
                </Text>
              )}
            </Section>
          )}
          {children}
        </Section>
      )}
      <Section height="auto" alignItems="stretch" grow={1} basis={18}>
        <FactsCard facts={facts} footer={footer} stacked={stackedFacts} />
      </Section>
    </Section>
  );
}
