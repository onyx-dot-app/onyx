"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import type { Route } from "next";
import { useTranslations } from "next-intl";
import {
  Badge,
  Button,
  type BadgeProps,
  Card,
  SelectButton,
  SelectCard,
  Tag,
  Text,
} from "@opal/components";
import { CardGrid, IllustrationContent, Section } from "@opal/layouts";
import SvgNoResult from "@opal/illustrations/no-result";
import {
  SvgBubbleText,
  SvgChevronDown,
  SvgChevronUp,
  SvgPlus,
  SvgSettings,
  SvgXCircle,
} from "@opal/icons";
import {
  NavLink,
  useNavigation,
  usePathname,
  useSearchParams,
} from "@opal/navigation";
import {
  customizeTabHref,
  CUSTOMIZE_SUBVIEW_PARAMS,
  type CustomizeTab,
} from "@/lib/customize/paths";
import {
  CUSTOMIZE_LIST_PARAMS,
  customizeListPath,
  customizeListQueries,
} from "@/sections/customize/useListCrumb";
import { usePanel } from "@/lib/customize/hooks";
import {
  CATALOG_PAGE_SIZE,
  SECTION_PREVIEW,
  isInstalled,
  type CatalogFilter,
  type CatalogSection,
  type InstallState,
} from "@/lib/customize/catalog";
import type { IconFunctionComponent, RichNodes, RichStr } from "@opal/types";
import CustomizeLayout from "@/sections/customize/CustomizeLayout";
import MoreMenu from "@/sections/customize/MoreMenu";
import PagedList from "@/sections/customize/PagedList";

/** The search of a tab's list, kept in `?q=` so a link opens it and the
 * list crumb returns to it. It also records the list's query for the crumb
 * (`customizeListQueries`). The input shows local text that the URL
 * follows; a navigation on the list's path (a link, Back, the crumb) loads
 * the search from the URL, so a link without `q` opens the list fresh. */
export function useCatalogQuery(
  tab: CustomizeTab
): [string, (query: string) => void] {
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const pathname = usePathname();
  const listPath = customizeListPath(tab, usePanel());
  const urlQuery = searchParams.get("q") ?? "";
  const [query, setLocalQuery] = useState(urlQuery);
  // The search this hook last wrote or loaded. The rendered URL can lag
  // behind the address bar, so the live URL decides whether a change came
  // from outside.
  const written = useRef(urlQuery);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- Read the live browser URL after a navigation and record the list query for the crumb.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    // Only the list's own URL, and not a subview on the same path.
    if (
      window.location.pathname !== listPath ||
      Object.values(CUSTOMIZE_SUBVIEW_PARAMS).some((name) => params.has(name))
    )
      return;
    // How the user left the list, for its crumb; other params are not the
    // list's.
    customizeListQueries.set(
      listPath,
      new URLSearchParams(
        [...params].filter(([name]) => CUSTOMIZE_LIST_PARAMS.includes(name))
      ).toString()
    );
    const live = params.get("q") ?? "";
    if (live === written.current) return;
    written.current = live;
    setLocalQuery(live);
  }, [searchParams, pathname, listPath]);
  function setQuery(next: string) {
    setLocalQuery(next);
    const params = new URLSearchParams(window.location.search);
    if (next.trim()) params.set("q", next);
    else params.delete("q");
    written.current = params.get("q") ?? "";
    const href = params.size > 0 ? `${listPath}?${params}` : listPath;
    navigation.go(href as Route, {
      replace: true,
      scroll: false,
      shallow: true,
    });
  }
  return [query, setQuery];
}

/** The Required badge of a card or a detail page's header. */
export function useRequiredBadge(required: boolean): BadgeProps | undefined {
  const t = useTranslations("customize.catalog.state");
  return required ? { title: t("required"), color: "info" } : undefined;
}

interface InstallControlProps {
  state: InstallState;
  /** The status beside the control, from `useSkillStatusBadge`: Required,
   * or Has errors. */
  status?: BadgeProps;
  /** The item's name, for the controls' accessible names. */
  name: string;
  onInstall?: () => void;
  /** Uninstall, in the menu of an item the user can uninstall. */
  onUninstall?: () => void;
  /** A skill's chat to try it in (`skillChatHref`), once it is on. */
  chatHref?: `/app?${string}`;
  disabled?: boolean;
}

/** A card's control at its end, for every install state: + to install;
 * the status badge (Required, or Has errors); "Always on"; and the "…" menu
 * of an item the user has, with Try in chat and Uninstall. */
export function InstallControl({
  state,
  status,
  name,
  onInstall,
  onUninstall,
  chatHref,
  disabled,
}: InstallControlProps) {
  const t = useTranslations("customize.catalog.state");
  const navigation = useNavigation();
  if (state === "install")
    return (
      <Button
        size="sm"
        prominence="tertiary"
        icon={SvgPlus}
        aria-label={t("installLabel", { name })}
        tooltip={t("installLabel", { name })}
        disabled={disabled}
        onClick={onInstall}
      />
    );
  const uninstall = state === "installed" ? onUninstall : undefined;
  const chat = isInstalled(state) ? chatHref : undefined;
  const label = state === "alwaysOn" ? t(state) : null;
  return (
    <Section
      flexDirection="row"
      justifyContent="end"
      alignItems="center"
      width="auto"
      height="auto"
      gap={0.5}
    >
      {status && <Badge {...status} />}
      {label && (
        <Text
          font="secondary-action"
          color="text-03"
          wordWrap="whitespace-nowrap"
        >
          {label}
        </Text>
      )}
      {(chat || uninstall) && (
        <MoreMenu
          label={t("menuLabel", { name })}
          items={[
            ...(chat
              ? [
                  {
                    kind: "action" as const,
                    id: "chat",
                    icon: SvgBubbleText,
                    title: t("tryInChat"),
                    onSelect: () => navigation.go(chat),
                  },
                ]
              : []),
            ...(uninstall
              ? [
                  {
                    kind: "action" as const,
                    id: "uninstall",
                    icon: SvgXCircle,
                    title: t("uninstall"),
                    danger: true,
                    disabled,
                    onSelect: uninstall,
                  },
                ]
              : []),
          ]}
        />
      )}
    </Section>
  );
}

export interface CatalogCard {
  id: string;
  icon: IconFunctionComponent;
  title: string;
  description?: string | RichNodes;
  /** A muted line under the name: the plugin of a plugin's skill. */
  note?: string;
  /** A short status after the name: a gray tag such as "Partly supported",
   * or a coloured badge such as a green "Connected". */
  badge?: string | BadgeProps;
  /** The item's page, the setup page of a catalog entry, or the admin page
   * of an integration that waits for setup: the name links to it, and a click anywhere on the card opens
   * it. An app that the user has not added has no page. */
  href?:
    | `/app/customize/${CustomizeTab}/${string}`
    | `/admin/${"integrations" | "plugins"}/${string}`;
  /** The control at the card's end, such as `InstallControl`. */
  control?: ReactNode;
}

/** One catalog item: its icon, name and control, then its description as
 * the main content. */
function CatalogItem({
  icon: Icon,
  title,
  description,
  note,
  badge,
  href,
  control,
}: CatalogCard) {
  const navigation = useNavigation();
  // The name is the card's link for the keyboard and screen readers; the
  // card answers the mouse only and takes no role or name, so its buttons
  // keep theirs.
  return (
    <SelectCard
      padding={4}
      state="empty"
      pointerOnly
      onClick={href ? () => navigation.go(href) : undefined}
    >
      <Section
        gap={2}
        alignItems="stretch"
        height="full"
        justifyContent="start"
      >
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="center"
          height="auto"
          gap={2}
        >
          <Section width="fit" height="auto">
            <Card padding={1.5} rounding={2} border="solid">
              <Icon size={20} />
            </Card>
          </Section>
          <Section gap={0} alignItems="stretch" height="auto" grow={1}>
            <Section
              flexDirection="row"
              justifyContent="start"
              alignItems="center"
              height="auto"
              gap={0.5}
            >
              {href ? (
                <NavLink
                  href={href}
                  className="min-w-0"
                  onClick={(event) => event.stopPropagation()}
                >
                  <Text
                    as="p"
                    font="main-ui-action"
                    color="text-05"
                    maxLines={1}
                    overflowTooltip
                  >
                    {title}
                  </Text>
                </NavLink>
              ) : (
                <Text
                  as="p"
                  font="main-ui-action"
                  color="text-05"
                  maxLines={1}
                  overflowTooltip
                >
                  {title}
                </Text>
              )}
              {typeof badge === "string" ? (
                <Tag title={badge} />
              ) : (
                badge && <Badge {...badge} />
              )}
            </Section>
            {note && (
              <Text
                as="p"
                font="secondary-body"
                color="text-03"
                maxLines={1}
                overflowTooltip
              >
                {note}
              </Text>
            )}
          </Section>
          {control && (
            <Section
              width="fit"
              height="auto"
              onClick={(event) => event.stopPropagation()}
            >
              {control}
            </Section>
          )}
        </Section>
        {typeof description === "string" ? (
          <Text
            as="p"
            font="secondary-body"
            color="text-03"
            maxLines={2}
            overflowTooltip
          >
            {description}
          </Text>
        ) : (
          description && (
            <Text as="div" font="secondary-body" color="text-03" maxLines={2}>
              {description}
            </Text>
          )
        )}
      </Section>
    </SelectCard>
  );
}

interface CatalogCardsProps {
  items: readonly CatalogCard[];
}

export function CatalogCards({ items }: CatalogCardsProps) {
  return (
    <CardGrid columns="one-to-two" gap={3} equalRows>
      {items.map((item) => (
        <CatalogItem key={item.id} {...item} />
      ))}
    </CardGrid>
  );
}

/** The cards of one category of a catalog. */
export interface CatalogSectionData extends CatalogSection<CatalogCard> {
  /** A link in the heading row, such as View plugins. */
  link?: { label: string; href: `/app/customize/${CustomizeTab}` };
}

interface CatalogSectionBlockProps {
  section: CatalogSectionData;
  /** Shows the cards in pages with no Show all, as during a search. */
  full: boolean;
  /** The search text. A new search starts at the first page. */
  query: string;
  /** Show all opened the section. */
  expanded: boolean;
  onExpandedChange: (expanded: boolean) => void;
}

/** One section of Discover: its heading, its first cards, and Show all
 * to open the rest in place. */
function CatalogSectionBlock({
  section,
  full,
  query,
  expanded,
  onExpandedChange,
}: CatalogSectionBlockProps) {
  const t = useTranslations("customize.catalog");
  const navigation = useNavigation();
  const sectionRef = useRef<HTMLDivElement>(null);
  const { key } = section;
  const title =
    "category" in key ? t(`sections.${key.category}`) : key.marketplace.name;
  const count = section.items.length;
  const capped = !full && !expanded && count > SECTION_PREVIEW;
  return (
    <Section
      ref={sectionRef}
      gap={2}
      alignItems="stretch"
      height="auto"
      role="region"
      aria-label={title}
    >
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="center"
        height="auto"
        gap={2}
      >
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="center"
          width="auto"
          height="auto"
          gap={1}
        >
          <Text as="h2" font="heading-section" color="text-04">
            {title}
          </Text>
          {"marketplace" in key && (
            <Text
              font="secondary-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
              {key.marketplace.repository
                ? t("marketplaceFrom", {
                    repository: key.marketplace.repository,
                  })
                : t("marketplaceHint")}
            </Text>
          )}
        </Section>
        {section.link && (
          <Button
            size="sm"
            prominence="tertiary"
            {...navigation.linkTo(section.link.href)}
          >
            {section.link.label}
          </Button>
        )}
      </Section>
      {capped ? (
        <CatalogCards items={section.items.slice(0, SECTION_PREVIEW)} />
      ) : (
        <PagedList
          items={section.items}
          pageSize={CATALOG_PAGE_SIZE}
          resetKey={query}
        >
          {(shown) => <CatalogCards items={shown} />}
        </PagedList>
      )}
      {count > SECTION_PREVIEW && !full && (
        <Button
          prominence="secondary"
          width="full"
          rightIcon={expanded ? SvgChevronUp : SvgChevronDown}
          aria-expanded={expanded}
          onClick={() => {
            // Show less removes the cards above the button, so bring the
            // section's heading back into view if it scrolled away.
            const top = sectionRef.current?.getBoundingClientRect().top ?? 0;
            if (expanded && top < 0)
              sectionRef.current?.scrollIntoView({ block: "start" });
            onExpandedChange(!expanded);
          }}
        >
          {expanded ? t("showLess") : t("showAll", { count })}
        </Button>
      )}
    </Section>
  );
}

interface CustomizeCatalogProps {
  tab: CustomizeTab;
  query: string;
  onQueryChange: (query: string) => void;
  /** Every section with items, in `groupBySection` order, after the search. */
  sections: CatalogSectionData[];
  /** The user can create items on this tab. The "Created by you" filter
   * shows for them, and for a user who already has items of their own. */
  canCreate: boolean;
  /** The tab has no items at all, whatever the search. */
  empty: boolean;
  /** Shown when the tab has no items at all. */
  emptyState: ReactNode;
  /** Above the sections during a search, such as matches on another tab. */
  searchHint?: ReactNode;
  /** A gear to this tab's admin page. */
  adminLink?: boolean;
  controls?: ReactNode;
  loading?: boolean;
  error?: string | false;
  /** Banners above the catalog and the page's dialogs. */
  children?: ReactNode;
}

/** The Skills, Plugins and Integrations tabs of Customize: Discover, in one
 * level of category sections, or what the user created (`?filter=mine`) in
 * one grid. Each item is under one filter only. */
export function CustomizeCatalog({
  tab,
  query,
  onQueryChange,
  sections,
  canCreate,
  empty,
  emptyState,
  searchHint,
  adminLink = false,
  controls,
  loading,
  error,
  children,
}: CustomizeCatalogProps) {
  const t = useTranslations("customize");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const chosen: CatalogFilter =
    searchParams.get("filter") === "mine" ? "mine" : "discover";
  const searching = query.trim() !== "";
  const mine = sections.find((section) => section.id === "mine");
  // A user who lost the create permission keeps the items they created.
  const filters = canCreate || mine !== undefined || chosen === "mine";
  const filter = filters ? chosen : "discover";
  // The sections that Show all opened (`?expanded=`), with the filter in the
  // URL, so a subpage's list crumb returns to the list with them, at its
  // first page.
  const expanded = new Set(
    searchParams.get("expanded")?.split(",").filter(Boolean) ?? []
  );
  function setExpanded(id: string, open: boolean) {
    const next = new Set(expanded);
    if (open) next.add(id);
    else next.delete(id);
    // The live URL: the rendered one can lag behind a search just typed.
    const params = new URLSearchParams(window.location.search);
    if (next.size > 0) params.set("expanded", [...next].join(","));
    else params.delete("expanded");
    const query = params.toString();
    navigation.go(
      query ? `${customizeTabHref(tab)}?${query}` : customizeTabHref(tab),
      { replace: true, scroll: false, shallow: true }
    );
  }
  // The filters are exclusive: the user's own items are only under Created
  // by you. Without the filter row, Discover holds everything.
  const shown =
    filter === "mine"
      ? mine
        ? [mine]
        : []
      : filters
        ? sections.filter((section) => section.id !== "mine")
        : sections;
  return (
    <CustomizeLayout
      tab={tab}
      description={t(`${tab}.description`)}
      query={query}
      onQueryChange={onQueryChange}
      loading={loading}
      error={error}
      headerChildren={
        filters && (
          <Section
            flexDirection="row"
            justifyContent="start"
            height="auto"
            gap={0.5}
          >
            {(["discover", "mine"] as const).map((option) => {
              // The search stays; Show all starts closed.
              const params = new URLSearchParams();
              if (option === "mine") params.set("filter", "mine");
              if (query.trim()) params.set("q", query);
              const link = navigation.linkTo(
                params.size > 0
                  ? `${customizeTabHref(tab)}?${params}`
                  : customizeTabHref(tab),
                { scroll: false, shallow: true }
              );
              return (
                <SelectButton
                  key={option}
                  size="lg"
                  rounding="full"
                  variant="select-heavy"
                  state={option === filter ? "selected" : "empty"}
                  aria-current={option === filter ? "page" : undefined}
                  href={link.href}
                  onClick={link.onClick}
                >
                  {t(`catalog.filters.${option}`)}
                </SelectButton>
              );
            })}
          </Section>
        )
      }
      controls={
        <>
          {adminLink && (
            <Button
              prominence="tertiary"
              icon={SvgSettings}
              aria-label={t(`${tab}.adminSettings`)}
              tooltip={t(`${tab}.adminSettings`)}
              {...navigation.linkTo(`/admin/${tab}` as const)}
            />
          )}
          {controls}
        </>
      }
    >
      {children}
      {searching && searchHint}
      {empty && !searching ? (
        emptyState
      ) : shown.length === 0 ? (
        searching ? (
          <CustomizeEmpty
            illustration={SvgNoResult}
            title={t(`${tab}.noMatches.title`)}
            description={t(`${tab}.noMatches.description`)}
            action={
              <Button prominence="secondary" onClick={() => onQueryChange("")}>
                {t(`${tab}.noMatches.clear`)}
              </Button>
            }
          />
        ) : (
          <Text as="p" font="main-ui-body" color="text-03">
            {filter === "mine"
              ? t("catalog.mineEmpty", { tab })
              : t("catalog.discoverEmpty")}
          </Text>
        )
      ) : filter === "mine" ? (
        <PagedList
          items={shown[0]?.items ?? []}
          pageSize={CATALOG_PAGE_SIZE}
          resetKey={query}
        >
          {(cards) => <CatalogCards items={cards} />}
        </PagedList>
      ) : (
        // A filter link drops `?expanded=`, so Show all starts closed.
        shown.map((section) => (
          <CatalogSectionBlock
            key={section.id}
            section={section}
            full={searching}
            query={query}
            expanded={expanded.has(section.id)}
            onExpandedChange={(open) => setExpanded(section.id, open)}
          />
        ))
      )}
    </CustomizeLayout>
  );
}

interface CustomizeEmptyProps {
  illustration: IconFunctionComponent;
  title: string | RichStr;
  description: string | RichStr;
  action?: ReactNode;
}

export function CustomizeEmpty({
  illustration,
  title,
  description,
  action,
}: CustomizeEmptyProps) {
  return (
    <Section gap={3} height="auto" padding={6}>
      <IllustrationContent
        illustration={illustration}
        title={title}
        description={description}
      />
      {action}
    </Section>
  );
}
