"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { PageLoader } from "@opal/loaders";
import { Badge, Tabs, Text, type BadgeProps } from "@opal/components";
import {
  Section,
  SettingsLayouts,
  type SettingsTrailItem,
} from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { CanLeaveContext } from "@/sections/customize/CustomizeDetailLayout";

export interface DetailTab<T extends string> {
  value: T;
  label: string | RichStr;
  /** A blue dot after the label; the text is its accessible name. */
  marker?: string;
  content: ReactNode;
  /** Keep the tab's state, such as unsaved edits, while another tab shows. */
  keepMounted?: boolean;
}

type CustomizePanelProps<T extends string> = (
  | {
      /** The pages above this one, outermost first, such as Plugins >
       * GitHub. The title row reads Plugins > GitHub > title, with no icon. */
      trail: SettingsTrailItem[];
      icon?: never;
    }
  | { trail?: undefined; icon?: IconFunctionComponent }
) & {
  /** In place of a trail, a link back to the parent page. A `BackLink` asks
   * `canLeave` before it opens. */
  back?: ReactNode;
  title: string | RichStr;
  description?: string | RichStr;
  /** A badge before the actions, such as Required. */
  badge?: BadgeProps;
  /** A mono line under the title, such as a source. */
  url?: string;
  status?: ReactNode;
  actions?: ReactNode;
  /** Return false to stay on the page, as for unsaved changes. */
  canLeave?: () => boolean;
  /** The item is not known yet. The page shows one loader and no header,
   * so the trail and title never change after they first show. */
  loading: boolean;
  error: string | false;
  /** The list has loaded and the item is not in it: the page shows the
   * first page of the trail and this message. */
  notFound?: string | false;
  /** Tabs above the children; null while their content loads. */
  tabs?: DetailTab<T>[] | null;
  tab?: T;
  onTabChange?: (tab: T) => void;
  children?: ReactNode;
};

/** A Customize subpage: its title continues the trail from its list, or
 * sits under a link back to its parent page. */
export default function CustomizePanel<T extends string = string>({
  trail,
  back,
  icon,
  title,
  description,
  badge,
  url,
  status,
  actions,
  canLeave,
  loading,
  error,
  notFound = false,
  tabs,
  tab,
  onTabChange,
  children,
}: CustomizePanelProps<T>) {
  const t = useTranslations("customize.detail");
  if (loading)
    return (
      <SettingsLayouts.Root width="lg" loading>
        <SettingsLayouts.Body />
      </SettingsLayouts.Root>
    );
  const listCrumb = trail?.[0];
  if (notFound && (listCrumb || back))
    return (
      <SettingsLayouts.Root width="lg">
        <SettingsLayouts.Header
          title={t("notFound")}
          {...(listCrumb ? { trail: [listCrumb] } : { back })}
        />
        <SettingsLayouts.Body>
          <Text as="p" font="main-ui-body" color="text-03">
            {notFound}
          </Text>
        </SettingsLayouts.Body>
      </SettingsLayouts.Root>
    );
  // A tab this user cannot see, for example from a shared link, shows the
  // first tab.
  const shown = tabs?.some((candidate) => candidate.value === tab)
    ? tab
    : tabs?.[0]?.value;
  return (
    <SettingsLayouts.Root width="lg" error={error}>
      <SettingsLayouts.Header
        title={title}
        description={description}
        back={
          back && (
            <CanLeaveContext.Provider value={canLeave}>
              {back}
            </CanLeaveContext.Provider>
          )
        }
        // A trail page asks `canLeave` before it opens.
        {...(trail
          ? {
              trail: trail.map((item) => ({
                ...item,
                onClick: (event: React.MouseEvent<HTMLElement>) => {
                  if (canLeave?.() === false) event.preventDefault();
                  else item.onClick?.(event);
                },
              })),
            }
          : { icon })}
        actions={
          actions || badge
            ? [
                <Section
                  key="actions"
                  flexDirection="row"
                  alignItems="center"
                  width="auto"
                  height="auto"
                  gap={1}
                >
                  {badge && <Badge {...badge} />}
                  {actions}
                </Section>,
              ]
            : undefined
        }
        stackActionsOnMobile
      >
        {(url || status) && (
          <Section gap={2} alignItems="start" height="auto" className="-mt-4">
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
        {tabs === null && <PageLoader />}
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
                <Tabs.Trigger
                  key={candidate.value}
                  value={candidate.value}
                  marker={candidate.marker}
                >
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

/** Where a create form's page sits: under the pages of a trail, or under a
 * link back to its parent page. */
export type CreatePageChrome = (
  | { trail: SettingsTrailItem[]; back?: undefined }
  | { trail?: undefined; back: ReactNode }
) & { canLeave?: () => boolean };

type CreatePageProps = CreatePageChrome & {
  parts: {
    title: string | RichStr;
    description?: string | RichStr;
    body: ReactNode;
    footer: ReactNode;
  };
};

/** An add or upload form on its own page, under a List > form trail or a
 * back link, with its buttons below the fields. */
export function CreatePage({ trail, back, parts, canLeave }: CreatePageProps) {
  return (
    <CustomizePanel
      {...(trail ? { trail } : { back })}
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
