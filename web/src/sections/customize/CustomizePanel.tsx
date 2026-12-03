"use client";

import { Fragment, type MouseEvent, type ReactNode } from "react";
import type { Route } from "next";
import { useNavigation } from "@opal/navigation";
import { useTranslations } from "next-intl";
import { Badge, Button, Tabs, Text, type BadgeProps } from "@opal/components";
import { SvgBlocks, SvgChevronRight } from "@opal/icons";
import { Section, SettingsLayouts } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";

/** One page above the open one in the breadcrumb, such as Plugins. */
export interface Crumb {
  label: string;
  icon?: IconFunctionComponent;
  onClick: () => void;
  /** With a URL the crumb is a link, so the unsaved-changes guard, which
   * watches links, can ask before it leaves. */
  href?: Route;
}

export interface DetailTab<T extends string> {
  value: T;
  label: string | RichStr;
  content: ReactNode;
  /** Keep the tab's state, such as unsaved edits, while another tab shows. */
  keepMounted?: boolean;
}

interface CustomizePanelProps<T extends string> {
  /** The pages above this one, outermost first, such as Plugins > GitHub. */
  trail?: Crumb[];
  /** In place of a breadcrumb, a link back to the parent page. */
  back?: ReactNode;
  /** The last breadcrumb, when it differs from the title. */
  current?: { label: string | RichStr; kind?: string };
  icon?: IconFunctionComponent;
  title: string | RichStr;
  description?: string | RichStr;
  /** A badge at the start of the description line, such as Required. */
  badge?: BadgeProps;
  /** A mono line under the title, such as a source. */
  url?: string;
  status?: ReactNode;
  actions?: ReactNode;
  /** Return false to stay on the page, as for unsaved changes. */
  canLeave?: () => boolean;
  loading: boolean;
  error: string | false;
  /** Tabs above the children; null until the item has loaded. */
  tabs?: DetailTab<T>[] | null;
  tab?: T;
  onTabChange?: (tab: T) => void;
  children?: ReactNode;
}

/** A Customize subpage: a breadcrumb back to its list, then the item. */
export default function CustomizePanel<T extends string = string>({
  trail,
  back,
  current,
  icon: Icon = SvgBlocks,
  title,
  description,
  badge,
  url,
  status,
  actions,
  canLeave,
  loading,
  error,
  tabs,
  tab,
  onTabChange,
  children,
}: CustomizePanelProps<T>) {
  // A tab this user cannot see, for example from a shared link, shows the
  // first tab.
  const shown = tabs?.some((candidate) => candidate.value === tab)
    ? tab
    : tabs?.[0]?.value;
  // The same settings header as the list pages: the breadcrumb above the
  // title, the actions at its end, and the source and status under it.
  return (
    <SettingsLayouts.Root width="lg" loading={loading} error={error}>
      <SettingsLayouts.Header
        icon={Icon}
        title={title}
        // With a badge, the description line is drawn below: the badge leads it.
        description={badge ? undefined : description}
        back={
          trail ? (
            <Breadcrumb
              trail={trail}
              current={current ?? { label: title }}
              canLeave={canLeave}
            />
          ) : (
            back
          )
        }
        actions={
          actions
            ? [
                <Section
                  key="actions"
                  flexDirection="row"
                  alignItems="center"
                  width="auto"
                  height="auto"
                  gap={1}
                >
                  {actions}
                </Section>,
              ]
            : undefined
        }
        stackActionsOnMobile
      >
        {/* The source and status read as part of the title block, so they
            sit closer than the header's gap. */}
        {(badge || url || status) && (
          <Section gap={2} alignItems="start" height="auto" className="-mt-4">
            {badge && (
              <Section
                flexDirection="row"
                justifyContent="start"
                alignItems="center"
                height="auto"
                gap={1}
                wrap
              >
                <Badge {...badge} />
                {description && (
                  <Text as="p" font="secondary-body" color="text-03">
                    {description}
                  </Text>
                )}
              </Section>
            )}
            {url && (
              <Text
                as="p"
                font="secondary-mono"
                color="text-03"
                maxLines={1}
                overflowTooltip
              >
                {url}
              </Text>
            )}
            {status}
          </Section>
        )}
      </SettingsLayouts.Header>
      <SettingsLayouts.Body>
        {tabs && (
          <Tabs
            value={shown}
            variant="underline"
            gap={6}
            onValueChange={(value) => {
              const next = tabs.find((candidate) => candidate.value === value);
              if (next) onTabChange?.(next.value);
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
        )}
        {children}
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}

interface BreadcrumbProps {
  trail: Crumb[];
  current: { label: string | RichStr; kind?: string };
  canLeave?: () => boolean;
}

/** Plugins > GitHub: each page above is a link back to it. */
function Breadcrumb({ trail, current, canLeave }: BreadcrumbProps) {
  const t = useTranslations("customize.drawer");
  const navigation = useNavigation();
  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      alignItems="center"
      height="auto"
      gap={0.5}
      wrap
    >
      {trail.map((crumb, index) => (
        <Fragment key={index}>
          <Button
            size="sm"
            prominence="tertiary"
            icon={crumb.icon}
            aria-label={t("backTo", { name: crumb.label })}
            {...(crumb.href
              ? (() => {
                  const link = navigation.linkTo(crumb.href, { scroll: false });
                  return {
                    href: link.href,
                    onClick: (event: MouseEvent<HTMLElement>) => {
                      if (canLeave?.() === false) event.preventDefault();
                      else link.onClick(event);
                    },
                  };
                })()
              : {
                  onClick: () => {
                    if (canLeave?.() !== false) crumb.onClick();
                  },
                })}
          >
            {crumb.label}
          </Button>
          <SvgChevronRight size={12} className="stroke-text-02" />
        </Fragment>
      ))}
      <Text font="main-ui-action" color="text-04" maxLines={1}>
        {current.label}
      </Text>
      {current.kind && (
        <Text font="secondary-body" color="text-03">
          {current.kind}
        </Text>
      )}
    </Section>
  );
}

interface PanelSectionProps {
  title: string | RichStr;
  action?: ReactNode;
  children: ReactNode;
}

export function PanelSection({ title, action, children }: PanelSectionProps) {
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="center"
        height="auto"
      >
        <Text as="h3" font="main-ui-action" color="text-04">
          {title}
        </Text>
        {action}
      </Section>
      {children}
    </Section>
  );
}

/** Where a create form's page sits: the pages above it. */
export interface CreatePageChrome {
  trail: Crumb[];
  /** The last breadcrumb. @default "Create" */
  label?: string;
  icon: IconFunctionComponent;
  canLeave?: () => boolean;
}

interface CreatePageProps extends CreatePageChrome {
  parts: {
    title: string | RichStr;
    description?: string | RichStr;
    body: ReactNode;
    footer: ReactNode;
  };
}

/** An add or upload form on its own page, under a List > Create breadcrumb,
 * with its buttons below the fields. */
export function CreatePage({
  trail,
  label,
  icon,
  parts,
  canLeave,
}: CreatePageProps) {
  const t = useTranslations("customize.drawer");
  return (
    <CustomizePanel
      trail={trail}
      current={{ label: label ?? t("create") }}
      icon={icon}
      title={parts.title}
      description={parts.description}
      canLeave={canLeave}
      loading={false}
      error={false}
    >
      <Section gap={2} alignItems="stretch" height="auto">
        {parts.body}
      </Section>
      <Section flexDirection="row" justifyContent="end" height="auto" gap={2}>
        {parts.footer}
      </Section>
    </CustomizePanel>
  );
}
