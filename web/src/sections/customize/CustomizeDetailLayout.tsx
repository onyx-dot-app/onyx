"use client";

import type { ReactNode } from "react";
import {
  Button,
  Card,
  CopyButton,
  Tabs,
  Text,
  type BadgeProps,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import { Section } from "@opal/layouts";
import { SvgArrowLeft, SvgBlocks } from "@opal/icons";
import type { Route } from "next";
import { useNavigation } from "@opal/navigation";
import { isRichNodes } from "@opal/utils";
import type { IconFunctionComponent, RichNodes, RichStr } from "@opal/types";
import CustomizePanel, {
  type Crumb,
} from "@/sections/customize/CustomizePanel";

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

export interface DetailTab<T extends string> {
  value: T;
  label: string | RichStr;
  content: ReactNode;
  /** Keep the tab's state, such as unsaved edits, while another tab shows. */
  keepMounted?: boolean;
}

interface CustomizeDetailLayoutProps<T extends string> {
  /** A link back to the parent page, when there is no `trail`. */
  back?: ReactNode;
  /** Shows the item as a Customize subpage under this breadcrumb, such as
   * Plugins > GitHub, in place of a settings page with a back link. */
  trail?: Crumb[];
  /** The last breadcrumb, when it differs from the title. */
  current?: { label: string | RichStr; kind?: string };
  icon?: IconFunctionComponent;
  title: string | RichStr;
  description?: string | RichStr;
  /** A badge at the start of the description line, such as Required. */
  badge?: BadgeProps;
  /** A mono line under the title on a subpage, such as a source. */
  url?: string;
  tags?: ReactNode;
  actions?: ReactNode[];
  loading: boolean;
  error: string | false;
  /** Null until the item has loaded. */
  tabs: DetailTab<T>[] | null;
  tab: T;
  onTabChange: (tab: T) => void;
  children?: ReactNode;
}

export default function CustomizeDetailLayout<T extends string>({
  back,
  trail,
  current,
  icon,
  title,
  description,
  badge,
  url,
  tags,
  actions,
  loading,
  error,
  tabs,
  tab,
  onTabChange,
  children,
}: CustomizeDetailLayoutProps<T>) {
  // A tab this user cannot see, for example from a shared link, shows the
  // first tab.
  const shown = tabs?.some((candidate) => candidate.value === tab)
    ? tab
    : tabs?.[0]?.value;
  const tabsView = tabs && (
    <Tabs
      value={shown}
      variant="underline"
      gap={6}
      onValueChange={(value) => {
        const next = tabs.find((candidate) => candidate.value === value);
        if (next) onTabChange(next.value);
      }}
    >
      <Tabs.List>
        {tabs.map((candidate) => (
          <Tabs.Trigger key={candidate.value} value={candidate.value}>
            {candidate.label}
          </Tabs.Trigger>
        ))}
      </Tabs.List>
      {tabs.map((candidate) => (
        <Tabs.Content
          key={candidate.value}
          value={candidate.value}
          keepMounted={candidate.keepMounted}
        >
          {candidate.content}
        </Tabs.Content>
      ))}
    </Tabs>
  );
  return (
    <CustomizePanel
      trail={trail}
      back={back}
      current={current}
      icon={icon ?? SvgBlocks}
      title={title}
      description={description}
      badge={badge}
      url={url}
      status={tags}
      actions={actions}
      loading={loading}
      error={error}
    >
      {tabsView}
      {children}
    </CustomizePanel>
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
  facts: DetailFact[];
  footer?: ReactNode;
}

/** The facts of an item in one gray card: label, then value, in two columns. */
export function FactsCard({ facts, footer }: FactsCardProps) {
  return (
    <Card padding={4} rounding={4} border="solid" color="background-tint-01">
      <Section gap={4} alignItems="stretch" height="auto">
        {facts.map((fact, index) => (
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
                    <Text
                      font={fact.mono ? "main-ui-mono" : "main-ui-body"}
                      color="text-04"
                    >
                      {fact.value}
                    </Text>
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
                ) : fact.oneLine && !isRichNodes(fact.value) ? (
                  <Text
                    font={fact.mono ? "main-ui-mono" : "main-ui-body"}
                    color="text-04"
                    maxLines={1}
                    overflowTooltip
                  >
                    {fact.value}
                  </Text>
                ) : (
                  <Text
                    font={fact.mono ? "main-ui-mono" : "main-ui-body"}
                    color="text-04"
                  >
                    {fact.value}
                  </Text>
                )}
              </Section>
            </Section>
          </Hoverable.Root>
        ))}
        {footer}
      </Section>
    </Card>
  );
}

interface DetailOverviewProps {
  /** Omit when the page header already shows the description. */
  description?: { label: string | RichStr; text: string | RichStr };
  facts: DetailFact[];
  footer?: ReactNode;
}

export function DetailOverview({
  description,
  facts,
  footer,
}: DetailOverviewProps) {
  return (
    <Section flexDirection="row" alignItems="start" height="auto" gap={6} wrap>
      {description !== undefined && (
        <Section gap={1} alignItems="stretch" height="auto" grow={3} basis={20}>
          <Text as="p" font="secondary-body" color="text-03">
            {description.label}
          </Text>
          <Text as="p" font="main-content-body" color="text-04">
            {description.text}
          </Text>
        </Section>
      )}
      <Section height="auto" alignItems="stretch" grow={1} basis={18}>
        <FactsCard facts={facts} footer={footer} />
      </Section>
    </Section>
  );
}
