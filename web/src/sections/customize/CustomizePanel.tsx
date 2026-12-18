"use client";

import type { ReactNode, RefObject } from "react";
import { useTranslations } from "next-intl";
import { PageLoader } from "@opal/loaders";
import {
  Button,
  Tabs,
  Text,
  type BadgeProps,
  type DropdownMenuItem,
  type DropdownWidth,
} from "@opal/components";
import {
  Section,
  SettingsLayouts,
  type SettingsHeaderBack,
  type SettingsTrailItem,
} from "@opal/layouts";
import { SvgBubbleText, SvgSettings, SvgTrash } from "@opal/icons";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import HeaderPrimaryButton from "@/sections/customize/HeaderPrimaryButton";
import MoreMenu from "@/sections/customize/MoreMenu";
import { useForgetGonePlace } from "@/lib/sidebar/hooks";

export interface DetailTab<T extends string> {
  value: T;
  label: string | RichStr;
  /** A blue dot after the label; the text is its accessible name. */
  marker?: string;
  content: ReactNode;
  /** Keep the tab's state, such as unsaved edits, while another tab shows. */
  keepMounted?: boolean;
}

/** An icon button of the header. */
interface HeaderIconAction {
  /** The tooltip and accessible name, which name the object, such as
   * "Edit skill". */
  label: string;
  onClick: () => void;
  disabled?: boolean;
}

/** The gear: a button, or a link to where the object is edited. */
type HeaderEditAction =
  | HeaderIconAction
  | (Omit<HeaderIconAction, "onClick"> & { href: string; onClick?: never });

interface HeaderPendingAction {
  /** More about what the button does, such as that it installs a whole
   * plugin. */
  tooltip?: string;
  onClick: () => void;
  /** In flight: the button shows its loader and ignores clicks, with its
   * usual look. */
  pending?: boolean;
  /** Goes on the element around the button, for a form that gives focus
   * back to it. */
  focusRef?: RefObject<HTMLSpanElement | null>;
}

/** Install, Connect or "Connect my account" when `on` is false; Uninstall,
 * Disconnect or "Disconnect my account" when it is true. */
export interface HeaderToggleAction extends HeaderPendingAction {
  on: boolean;
  /** The label while on. @default "Uninstall" */
  onLabel?: string | RichStr;
  /** The label while off. @default "Install" */
  offLabel?: string | RichStr;
  onAriaLabel?: string;
  offAriaLabel?: string;
}

/** A primary action that is not a toggle, such as Add on a list page. */
export interface HeaderPlainAction extends HeaderPendingAction {
  label: string | RichStr;
  ariaLabel?: string;
}

export type HeaderPrimaryAction = HeaderToggleAction | HeaderPlainAction;

/** The primary action, or the text of why the toggle cannot change now,
 * such as "Used by Plugin X". A block that lasts has no primary action: the
 * title badge says why. */
export type HeaderPrimary = HeaderPrimaryAction | { reason: ReactNode };

/** The actions of a detail page. Each slot has one place, left to right:
 * Edit, Delete, the secondary, the primary action, then More. An empty slot takes
 * no space, and the others keep their order. Try in chat places itself: a
 * labeled button when it is the header's only button, else the last item of
 * More. */
export interface DetailHeader {
  /** The gear: opens where the object is edited. */
  edit?: HeaderEditAction;
  /** The trash: opens the confirmation of a delete for everyone. */
  remove?: HeaderIconAction;
  /** The "…" menu: rare actions that manage the object and have no other
   * place. Never Edit, Delete, Share or the primary action. */
  overflow?: {
    label: string;
    items: DropdownMenuItem[];
    /** The open list's width. @default 40 */
    width?: DropdownWidth;
  };
  /** One labeled button, such as Share or Test connection. Labeled buttons
   * have no icon: only the icon buttons do. */
  secondary?: {
    label: string | RichStr;
    ariaLabel?: string;
    onClick: () => void;
    disabled?: boolean;
  };
  /** The rightmost button: the toggle of a detail page, or the action of a
   * list page. */
  primary?: HeaderPrimary;
  /** Try in chat: opens a chat with the item picked. Alone it is a labeled
   * button; beside any other button it goes in More. */
  tryInChat?: { onClick: () => void };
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
  /** In place of a trail, a link back to the parent page. It asks
   * `canLeave` before it opens. */
  back?: SettingsHeaderBack;
  title: string | RichStr;
  /** Makes the title editable in place: a pencil on hover, then a field
   * with Save and Cancel. Resolves to the error the field shows, or to null
   * once saved. */
  onTitleSave?: (title: string) => Promise<string | null>;
  description?: string | RichStr;
  /** A status beside the title, such as Required or Needs setup. */
  badge?: BadgeProps;
  status?: ReactNode;
  header?: DetailHeader;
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
  /** The body takes the height left in the window, for content that grows
   * to fit it, such as the file viewer of a skill. */
  fill?: boolean;
  children?: ReactNode;
};

/** A Customize subpage: its title continues the trail from its list, or
 * sits under a link back to its parent page. */
export default function CustomizePanel<T extends string = string>({
  trail,
  back,
  icon,
  title,
  onTitleSave,
  description,
  badge,
  status,
  header,
  canLeave,
  loading,
  error,
  notFound = false,
  tabs,
  tab,
  onTabChange,
  fill = false,
  children,
}: CustomizePanelProps<T>) {
  const t = useTranslations("customize.detail");
  const headerCopy = useTranslations("customize.detail.header");
  useForgetGonePlace(!!notFound);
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
  const primary = header?.primary;
  const tryInChat = header?.tryInChat;
  const overflowItems = header?.overflow?.items ?? [];
  // Try in chat is a button of its own only when nothing else is one.
  const tryInChatAlone =
    !!tryInChat &&
    !header?.edit &&
    !header?.remove &&
    !header?.secondary &&
    !(primary && !("reason" in primary)) &&
    overflowItems.length === 0;
  const moreItems: DropdownMenuItem[] =
    tryInChat && !tryInChatAlone
      ? [
          ...overflowItems,
          {
            kind: "action",
            id: "try-in-chat",
            icon: SvgBubbleText,
            title: headerCopy("tryInChat"),
            onSelect: tryInChat.onClick,
          },
        ]
      : overflowItems;
  const actions = [
    header?.edit && (
      <Button
        key="edit"
        prominence="tertiary"
        icon={SvgSettings}
        aria-label={header.edit.label}
        tooltip={header.edit.label}
        disabled={header.edit.disabled}
        {...("href" in header.edit
          ? { href: header.edit.href }
          : { onClick: header.edit.onClick })}
      />
    ),
    header?.remove && (
      <Button
        key="remove"
        prominence="tertiary"
        icon={SvgTrash}
        aria-label={header.remove.label}
        tooltip={header.remove.label}
        disabled={header.remove.disabled}
        onClick={header.remove.onClick}
      />
    ),
    header?.secondary && (
      <Button
        key="secondary"
        prominence="secondary"
        aria-label={header.secondary.ariaLabel}
        disabled={header.secondary.disabled}
        onClick={header.secondary.onClick}
      >
        {header.secondary.label}
      </Button>
    ),
    primary &&
      ("reason" in primary ? (
        // As tall as the buttons, so the text sits on their center line.
        // 2.25rem: the height of a header button (`lg`).
        <Section
          key="primary"
          justifyContent="center"
          width="auto"
          height="auto"
          minHeight={2.25}
        >
          {primary.reason}
        </Section>
      ) : (
        <HeaderPrimaryButton key="primary" action={primary} />
      )),
    tryInChatAlone && (
      <Button
        key="tryInChat"
        prominence="secondary"
        onClick={tryInChat.onClick}
      >
        {headerCopy("tryInChat")}
      </Button>
    ),
    moreItems.length > 0 && (
      <MoreMenu
        key="overflow"
        header
        label={header?.overflow?.label ?? headerCopy("moreActions")}
        items={moreItems}
        width={header?.overflow?.width}
      />
    ),
  ].filter(Boolean);
  return (
    <SettingsLayouts.Root width="lg" error={error} fill={fill}>
      <SettingsLayouts.Header
        title={title}
        badge={badge}
        editable={onTitleSave !== undefined}
        onTitleSave={onTitleSave}
        description={description}
        // The back link and a trail page ask `canLeave` before they open.
        back={
          back && {
            ...back,
            onClick: (event) => {
              if (canLeave?.() === false) event.preventDefault();
              else back.onClick?.(event);
            },
          }
        }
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
        actions={actions.length > 0 ? actions : undefined}
        stackActionsOnMobile
      >
        {status && (
          <Section gap={2} alignItems="start" height="auto" className="-mt-4">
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
            fill={fill}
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
  | { trail?: undefined; back: SettingsHeaderBack }
) & { canLeave?: () => boolean };

type CreatePageProps = CreatePageChrome & {
  /** The body takes the height left in the window, and its content can grow
   * to fit it. */
  fill?: boolean;
  parts: {
    title: string | RichStr;
    description?: string | RichStr;
    body: ReactNode;
    footer: ReactNode;
  };
};

/** An add or upload form on its own page, under a List > form trail or a
 * back link, with its buttons below the fields. */
export function CreatePage({
  trail,
  back,
  parts,
  canLeave,
  fill = false,
}: CreatePageProps) {
  return (
    <CustomizePanel
      {...(trail ? { trail } : { back })}
      title={parts.title}
      description={parts.description}
      canLeave={canLeave}
      loading={false}
      error={false}
      fill={fill}
    >
      <Section
        gap={2}
        alignItems="stretch"
        height="auto"
        grow={fill ? 1 : undefined}
      >
        {parts.body}
      </Section>
      <Section flexDirection="row" justifyContent="end" height="auto" gap={2}>
        {parts.footer}
      </Section>
    </CustomizePanel>
  );
}
