"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, Card, CopyButton, Text } from "@opal/components";
import { Hoverable } from "@opal/core";
import { Section } from "@opal/layouts";
import { SvgArrowLeft } from "@opal/icons";
import type { Route } from "next";
import { useNavigation } from "@opal/navigation";
import { isRichNodes } from "@opal/utils";
import type { RichNodes, RichStr } from "@opal/types";

interface BackLinkProps<T extends string> {
  to: Route<T>;
  label: string | RichStr;
}

export function BackLink<T extends string>({ to, label }: BackLinkProps<T>) {
  const navigation = useNavigation();
  return (
    <Button
      prominence="tertiary"
      icon={SvgArrowLeft}
      {...navigation.linkTo(to)}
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
}

/** The facts of an item in one gray card: label, then value, in two columns. */
export function FactsCard({ facts, footer }: FactsCardProps) {
  return (
    <Card padding={4} rounding={4} border="solid" color="background-tint-01">
      <Section gap={4} alignItems="stretch" height="auto">
        {facts
          .filter((fact): fact is DetailFact => Boolean(fact))
          .map((fact, index) => {
            const font = fact.mono ? "main-ui-mono" : "main-ui-body";
            const value =
              fact.oneLine && !isRichNodes(fact.value) ? (
                <Text font={font} color="text-04" maxLines={1} overflowTooltip>
                  {fact.value}
                </Text>
              ) : (
                <Text font={font} color="text-04">
                  {fact.value}
                </Text>
              );
            return (
              <Hoverable.Root key={index} group={`fact-${index}`}>
                <Section
                  flexDirection="row"
                  alignItems="start"
                  height="auto"
                  gap={4}
                >
                  <Section alignItems="start" height="auto" grow={1} basis={0}>
                    <Text font="main-ui-body" color="text-03">
                      {fact.label}
                    </Text>
                  </Section>
                  <Section
                    alignItems="stretch"
                    height="auto"
                    grow={1}
                    basis={0}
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
    </Card>
  );
}

interface DetailOverviewProps {
  /** The text beside the facts, labeled "Description" unless `label` names
   * it. An empty text shows that there is no description. Omit when the
   * page header already shows the description. */
  description?: {
    text: string | null;
    label?: string | RichStr;
  };
  facts: FactsCardProps["facts"];
  footer?: ReactNode;
}

export function DetailOverview({
  description,
  facts,
  footer,
}: DetailOverviewProps) {
  const t = useTranslations("customize.detail");

  return (
    <Section flexDirection="row" alignItems="start" height="auto" gap={6} wrap>
      {description !== undefined && (
        <Section alignItems="stretch" height="auto" grow={3} basis={20}>
          <Section gap={1} alignItems="stretch" height="auto">
            <Text as="p" font="secondary-body" color="text-03">
              {description.label ?? t("description")}
            </Text>
            <Text as="p" font="main-content-body" color="text-04">
              {description.text || t("noDescription")}
            </Text>
          </Section>
        </Section>
      )}
      <Section height="auto" alignItems="stretch" grow={1} basis={18}>
        <FactsCard facts={facts} footer={footer} />
      </Section>
    </Section>
  );
}
