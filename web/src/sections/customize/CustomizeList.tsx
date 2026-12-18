"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import type { Route } from "next";
import { useLocale, useTranslations } from "next-intl";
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
import { Hoverable } from "@opal/core";
import SvgNoResult from "@opal/illustrations/no-result";
import {
  SvgArrowRight,
  SvgChevronDown,
  SvgChevronUp,
  SvgSettings,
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
  searchItems,
} from "@/lib/customize/catalog";
import {
  needsYouFirst,
  PLACEMENT_SECTIONS,
  type Placement,
  type PlacementSection,
} from "@/lib/customize/placement";
import { useMarketplaceTitle } from "@/lib/marketplaces/hooks";
import type { IconFunctionComponent, RichNodes, RichStr } from "@opal/types";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import CustomizeLayout from "@/sections/customize/CustomizeLayout";
import PagedList from "@/sections/customize/PagedList";
import {
  catalogHoverGroup,
  usePlacementLine,
  type RowHeading,
} from "@/sections/customize/PlacementRow";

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
  /** What the gray tag means, on hover. */
  badgeTooltip?: string;
  /** The item's page, the setup page of a catalog entry, or the admin page
   * of an integration that waits for setup: the name links to it, and a click anywhere on the card opens
   * it. An app that the user has not added has no page. */
  href?:
    | `/app/customize/${CustomizeTab}/${string}`
    | `/admin/${"integrations" | "plugins"}/${string}`;
  /** The control at the card's end, such as `RowControl`. */
  control?: ReactNode;
}

/** One catalog item: its icon, name and control, then its description as
 * the main content. */
function CatalogItem({
  id,
  icon: Icon,
  title,
  description,
  note,
  badge,
  badgeTooltip,
  href,
  control,
}: CatalogCard) {
  const navigation = useNavigation();
  // The name is the card's link for the keyboard and screen readers; the
  // card answers the mouse only and takes no role or name, so its buttons
  // keep theirs. The card is the hover group of its control's "+".
  return (
    <Hoverable.Root group={catalogHoverGroup(id)} height="full">
      <SelectCard
        padding={4}
        state="empty"
        height="full"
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
                  <Tag title={badge} tooltip={badgeTooltip} />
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
    </Hoverable.Root>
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

/** A row of a tab with its place. The catalog writes its line under the
 * heading the row shows under; `linePrefix` starts it. A search matches
 * `searchText`. */
export interface PlacedCard {
  card: Omit<CatalogCard, "note">;
  placement: Placement;
  linePrefix?: string;
  searchText: string;
}

interface CatalogSectionBlockProps {
  title: string;
  /** Show all: the section's own page. */
  showAll?: `/app/customize/${CustomizeTab}?${string}`;
  children: ReactNode;
}

/** One section of a tab: its heading, Show all, and its rows. */
function CatalogSectionBlock({
  title,
  showAll,
  children,
}: CatalogSectionBlockProps) {
  const t = useTranslations("customize.catalog.placement");
  const navigation = useNavigation();
  return (
    <Section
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
        <Text as="h2" font="heading-section" color="text-04">
          {title}
        </Text>
        {showAll && (
          <Button
            size="sm"
            prominence="tertiary"
            rightIcon={SvgArrowRight}
            {...navigation.linkTo(showAll)}
          >
            {t("showAll")}
          </Button>
        )}
      </Section>
      {children}
    </Section>
  );
}

interface CustomizeCatalogProps {
  tab: CustomizeTab;
  query: string;
  onQueryChange: (query: string) => void;
  /** Every placed row of the tab, in the order of its section; the search
   * filters them. */
  rows: readonly PlacedCard[];
  /** Matches that only a search shows, after the rows, such as the skills
   * inside a plugin. */
  searchRows?: readonly CatalogCard[];
  /** The tab has no items at all, whatever the search. */
  empty: boolean;
  emptyState: ReactNode;
  /** Above the matches during a search, such as matches on another tab. */
  searchHint?: ReactNode;
  /** The gear to this tab's admin page. */
  adminLink?: boolean;
  controls?: ReactNode;
  loading?: boolean;
  error?: string | false;
  /** Banners above the sections, and the page's dialogs. */
  children?: ReactNode;
}

/** A Customize tab: Your …, From your organization, From your marketplaces
 * and From Onyx, each up to `SECTION_PREVIEW` rows with Show all, which
 * opens the section's own page (`?section=`) with search and paging. The
 * Your … page splits its rows into Active and Not active. The From your
 * marketplaces page has a section per marketplace, the company's first,
 * each with Show all to the marketplace's own page (`&marketplace=`). A
 * search lists the matches of every section. */
export function CustomizeCatalog({
  tab,
  query,
  onQueryChange,
  rows,
  searchRows = [],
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
  const locale = useLocale();
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  // The `?section=` of the list: the section whose own page is open.
  const sectionParam = searchParams.get("section");
  const open =
    PLACEMENT_SECTIONS.find((section) => section === sectionParam) ?? null;
  // A marketplace's own page; an id that no marketplace has is not
  // available.
  const marketplaceParam = searchParams.get("marketplace");
  const marketplaceId =
    open === "marketplaces" && marketplaceParam ? marketplaceParam : null;
  const marketplaceTitle = useMarketplaceTitle();
  // The marketplaces of the rows, whatever the search, the company's first:
  // they head the pages of From your marketplaces.
  const marketplaceList = [
    ...new Map(
      rows.flatMap(({ placement: { source } }) =>
        source.kind === "marketplace" ? [[source.id, source] as const] : []
      )
    ).values(),
  ].sort(
    (a, b) =>
      Number(a.personal) - Number(b.personal) || a.name.localeCompare(b.name)
  );
  const openMarketplace = marketplaceList.find(
    (marketplace) => marketplace.id === marketplaceId
  );
  const inMarketplace = (row: PlacedCard, id: string) =>
    row.placement.source.kind === "marketplace" &&
    row.placement.source.id === id;
  const marketplacesHref =
    `${customizeTabHref(tab)}?section=marketplaces` as const;
  const line = usePlacementLine();
  const searching = query.trim() !== "";
  const matches = searchItems(rows, query, locale, (row) => row.searchText);
  const card = (row: PlacedCard, heading: RowHeading): CatalogCard => ({
    ...row.card,
    note: line(row.placement, heading, row.linePrefix),
  });
  const title = (section: PlacementSection) =>
    t(`catalog.placement.sections.${section}`, { tab });
  const ordered = (section: PlacementSection) => {
    const inSection = matches.filter(
      (row) => row.placement.section === section
    );
    return section === "yours"
      ? needsYouFirst(inSection, (row) => row.placement)
      : inSection;
  };
  const paged = (cards: readonly CatalogCard[]) => (
    <PagedList items={cards} pageSize={CATALOG_PAGE_SIZE} resetKey={query}>
      {(shown) => <CatalogCards items={shown} />}
    </PagedList>
  );
  const noMatches = (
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
  );

  function sectionPage(section: PlacementSection) {
    const inSection = ordered(section).filter(
      (row) => marketplaceId === null || inMarketplace(row, marketplaceId)
    );
    const groups =
      section === "yours"
        ? [
            {
              key: "active" as const,
              rows: inSection.filter((row) => row.placement.active),
            },
            {
              key: "notActive" as const,
              rows: inSection.filter((row) => !row.placement.active),
            },
          ].filter((group) => group.rows.length > 0)
        : null;
    if (inSection.length === 0)
      return searching ? (
        noMatches
      ) : (
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={t("catalog.placement.sectionEmpty")}
          description={t(`${tab}.description`)}
        />
      );
    if (groups)
      return groups.map((group) => (
        <CatalogSectionBlock
          key={group.key}
          title={t(`catalog.placement.${group.key}`)}
        >
          {paged(group.rows.map((row) => card(row, group.key)))}
        </CatalogSectionBlock>
      ));
    if (section === "marketplaces" && marketplaceId === null)
      return marketplaceList.map((marketplace) => {
        const own = inSection.filter((row) =>
          inMarketplace(row, marketplace.id)
        );
        if (own.length === 0) return null;
        return (
          <CatalogSectionBlock
            key={marketplace.id}
            title={marketplaceTitle(marketplace)}
            showAll={
              own.length > SECTION_PREVIEW
                ? `${marketplacesHref}&marketplace=${encodeURIComponent(marketplace.id)}`
                : undefined
            }
          >
            <CatalogCards
              items={own
                .slice(0, SECTION_PREVIEW)
                .map((row) => card(row, "marketplace"))}
            />
          </CatalogSectionBlock>
        );
      });
    return paged(
      inSection.map((row) =>
        card(row, marketplaceId === null ? section : "marketplace")
      )
    );
  }

  function mainPage() {
    if (searching) {
      const matches = [
        ...PLACEMENT_SECTIONS.flatMap((section) =>
          ordered(section).map((row) => card(row, null))
        ),
        ...searchRows,
      ];
      return (
        <>
          {searchHint}
          {matches.length === 0 ? noMatches : paged(matches)}
        </>
      );
    }
    if (empty) return emptyState;
    return PLACEMENT_SECTIONS.map((section) => {
      const inSection = ordered(section);
      if (inSection.length === 0) return null;
      return (
        <CatalogSectionBlock
          key={section}
          title={title(section)}
          // From your marketplaces opens a page that groups them by
          // marketplace, so its Show all always shows.
          showAll={
            section === "marketplaces" || inSection.length > SECTION_PREVIEW
              ? `${customizeTabHref(tab)}?section=${section}`
              : undefined
          }
        >
          <CatalogCards
            items={inSection
              .slice(0, SECTION_PREVIEW)
              .map((row) => card(row, section))}
          />
        </CatalogSectionBlock>
      );
    });
  }

  // A marketplace id that matches none, malformed or unknown, is not
  // available, as every item page says.
  if (marketplaceId !== null && !openMarketplace && !loading && !error)
    return (
      <CustomizePanel
        trail={[
          { label: t(`tabs.${tab}`), href: customizeTabHref(tab) },
          { label: title("marketplaces"), href: marketplacesHref },
        ]}
        title=""
        loading={false}
        error={false}
        notFound={t("detail.notFoundMessage", { kind: "marketplace" })}
      />
    );

  return (
    <CustomizeLayout
      tab={tab}
      sectionTitle={
        openMarketplace
          ? marketplaceTitle(openMarketplace)
          : open
            ? title(open)
            : undefined
      }
      sectionTrail={
        openMarketplace
          ? [{ label: title("marketplaces"), href: marketplacesHref }]
          : undefined
      }
      description={t(`${tab}.description`)}
      query={query}
      onQueryChange={onQueryChange}
      loading={loading}
      error={error}
      controls={
        !open && (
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
        )
      }
    >
      {children}
      {open ? sectionPage(open) : mainPage()}
    </CustomizeLayout>
  );
}
