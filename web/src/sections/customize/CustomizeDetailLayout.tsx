"use client";

import { createContext, useContext, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, CopyButton, Text } from "@opal/components";
import { Hoverable } from "@opal/core";
import { Section } from "@opal/layouts";
import { SvgArrowLeft } from "@opal/icons";
import type { Route } from "next";
import { useNavigation } from "@opal/navigation";
import { isRichNodes } from "@opal/utils";
import type { RichNodes, RichStr } from "@opal/types";
import DetailSection, {
  DetailColumns,
  DetailSectionRow,
} from "@/sections/customize/DetailSection";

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
  /** The pencil at the end of the row, which opens where the fact changes. */
  edit?: { label: string; onClick: () => void };
}

interface FactsCardProps {
  /** A false or null entry is a fact that does not apply. */
  facts: (DetailFact | false | null)[];
  footer?: ReactNode;
}

/** The facts of an item in one card: each label above its value. */
function FactsCard({ facts, footer }: FactsCardProps) {
  const t = useTranslations("customize.detail");
  return (
    <DetailSection title={t("facts")}>
      {facts
        .filter((fact): fact is DetailFact => Boolean(fact))
        .map((fact, index) => {
          const font = fact.mono ? "main-ui-mono" : "main-ui-body";
          // Code, such as @plugin:skill or a URL, reads left to right in a
          // right-to-left language too.
          const dir = fact.mono ? "ltr" : undefined;
          const value =
            fact.oneLine && !isRichNodes(fact.value) ? (
              <Text
                font={font}
                color="text-04"
                dir={dir}
                maxLines={1}
                overflowTooltip
              >
                {fact.value}
              </Text>
            ) : (
              <Text font={font} color="text-04" dir={dir}>
                {fact.value}
              </Text>
            );
          return (
            <DetailSectionRow key={index} label={fact.label} edit={fact.edit}>
              {fact.copy ? (
                <Hoverable.Root group={`fact-${index}`}>
                  <Section
                    flexDirection="row"
                    justifyContent="start"
                    alignItems="center"
                    height="auto"
                    gap={0.5}
                  >
                    {/* Takes the row's width: the value wraps by the
                        column, not by its narrowest word. */}
                    <Section
                      alignItems="start"
                      height="auto"
                      grow={1}
                      basis={0}
                      className="min-w-0 [overflow-wrap:anywhere]"
                    >
                      {value}
                    </Section>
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
                </Hoverable.Root>
              ) : (
                <Section
                  // A left-to-right value keeps to the start of the row: a
                  // full-width one would align left in a right-to-left
                  // language. It stays within the row, so a one-line value
                  // is cut.
                  alignItems={dir ? "start" : "stretch"}
                  height="auto"
                  className="min-w-0 [overflow-wrap:anywhere] [&>*]:max-w-full"
                >
                  {value}
                </Section>
              )}
            </DetailSectionRow>
          );
        })}
      {footer}
    </DetailSection>
  );
}

type DetailOverviewProps = {
  facts: FactsCardProps["facts"];
  footer?: ReactNode;
} & (
  | {
      /** The text beside the facts, labeled "Description" unless `label`
       * names it. An empty text shows that there is no description. Omit
       * when the page header already shows the description. */
      description?: {
        text: string | null;
        label?: string | RichStr;
      };
      /** Sections under the description, in its column. */
      children?: ReactNode;
      main?: never;
    }
  | {
      /** The cards beside the facts, in place of the description, such as
       * fields the user edits in place. */
      main: ReactNode;
      description?: never;
      children?: never;
    }
);

export function DetailOverview({
  description,
  main,
  facts,
  footer,
  children,
}: DetailOverviewProps) {
  const t = useTranslations("customize.detail");
  const factsCard = <FactsCard facts={facts} footer={footer} />;
  if (main !== undefined)
    return <DetailColumns main={main} facts={factsCard} />;
  if (description === undefined) return factsCard;
  const label = description.label ?? t("description");
  return (
    <DetailColumns
      main={
        <>
          <DetailSection
            title={typeof label === "string" ? label : t("description")}
          >
            <DetailSectionRow label={label}>
              <Text
                as="p"
                font="main-ui-body"
                color={description.text ? "text-04" : "text-03"}
              >
                {description.text || t("noDescription")}
              </Text>
            </DetailSectionRow>
          </DetailSection>
          {children}
        </>
      }
      facts={factsCard}
    />
  );
}
