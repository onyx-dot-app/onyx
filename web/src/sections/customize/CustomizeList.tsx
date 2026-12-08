"use client";

import {
  Children,
  isValidElement,
  useEffect,
  useRef,
  useState,
  type MouseEventHandler,
  type ReactNode,
} from "react";
import { useTranslations } from "next-intl";
import {
  Badge,
  Button,
  Card,
  Divider,
  Dropdown,
  SelectButton,
  SelectCard,
  Text,
  TextButton,
  type DropdownMenuItem,
} from "@opal/components";
import { CardGrid, IllustrationContent, Section } from "@opal/layouts";
import {
  SvgArrowRight,
  SvgChevronRight,
  SvgFilter,
  SvgPlus,
  SvgSettings,
} from "@opal/icons";
import { richNodes } from "@opal/utils";
import { useNavigation, usePathname } from "@opal/navigation";
import { customizeTabHref, type CustomizeTab } from "@/lib/customize/paths";
import type { IconFunctionComponent, RichNodes, RichStr } from "@opal/types";
import CustomizeLayout from "@/sections/customize/CustomizeLayout";
import MoreMenu from "@/sections/customize/MoreMenu";

interface CustomizeGroupProps {
  title: string | RichStr;
  children: ReactNode;
}

export function CustomizeGroup({ title, children }: CustomizeGroupProps) {
  const rows = Children.toArray(children);
  if (rows.length === 0) return null;
  return (
    <Section
      gap={1}
      alignItems="stretch"
      height="auto"
      role="region"
      aria-label={typeof title === "string" ? title : title.raw}
    >
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        height="auto"
        gap={0.5}
      >
        <Text font="main-ui-action" color="text-04">
          {title}
        </Text>
        <Badge title={String(rows.length)} />
      </Section>
      <Section gap={0} alignItems="stretch" height="auto">
        {rows.map((row, index) => (
          <Section
            key={isValidElement(row) && row.key !== null ? row.key : index}
            gap={0}
            height="auto"
          >
            {index > 0 && (
              <Divider paddingParallel={0} paddingPerpendicular={0} />
            )}
            {row}
          </Section>
        ))}
      </Section>
    </Section>
  );
}

const ALL_TAB = "__all";
const INSTALLED_TAB = "__installed";

interface CatalogPillsProps {
  /** The open source; null for All. */
  value: string | null;
  /** The pills after All. */
  sources: { value: string; title: string }[];
  onChange: (value: string | null) => void;
  /** The title of a last pill, selected, for the `/installed` view. */
  installed?: string;
  /** Shown after the pills, such as a link to manage the sources. */
  trailing?: ReactNode;
}

/** All and the sources of a catalog, as large pills under the page title. */
function CatalogPills({
  value,
  sources,
  onChange,
  installed,
  trailing,
}: CatalogPillsProps) {
  const t = useTranslations("customize.catalog");
  const scroller = useRef<HTMLDivElement>(null);
  // With one source there is nothing to pick; the trailing control still
  // shows.
  const options =
    sources.length > 0 || installed
      ? [
          { value: ALL_TAB, title: t("all") },
          ...sources,
          ...(installed ? [{ value: INSTALLED_TAB, title: installed }] : []),
        ]
      : [];
  // Pills cut off at the right edge fade out, so the row reads as one that
  // scrolls.
  const [moreRight, setMoreRight] = useState(false);
  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const update = () =>
      setMoreRight(
        element.scrollLeft + element.clientWidth < element.scrollWidth - 1
      );
    update();
    element.addEventListener("scroll", update, { passive: true });
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => {
      element.removeEventListener("scroll", update);
      observer.disconnect();
    };
  }, [options.length]);
  if (options.length === 0 && !trailing) return null;
  const selected = installed ? INSTALLED_TAB : (value ?? ALL_TAB);
  return (
    <Section flexDirection="row" alignItems="center" height="auto" gap={1}>
      {/* The pills scroll sideways; the trailing control stays at the end. */}
      <div
        ref={scroller}
        className="min-w-0 grow basis-0 overflow-x-auto no-scrollbar"
        style={
          moreRight
            ? {
                maskImage:
                  "linear-gradient(to right, black calc(100% - 3rem), transparent)",
              }
            : undefined
        }
      >
        <Section
          flexDirection="row"
          justifyContent="start"
          width="fit"
          height="auto"
          gap={0.5}
        >
          {options.map((option) => (
            <Section
              key={option.value}
              width="fit"
              height="auto"
              className="shrink-0"
            >
              <SelectButton
                size="lg"
                rounding="full"
                variant="select-heavy"
                state={option.value === selected ? "selected" : "empty"}
                onClick={() => {
                  if (option.value !== INSTALLED_TAB)
                    onChange(option.value === ALL_TAB ? null : option.value);
                }}
              >
                {option.title}
              </SelectButton>
            </Section>
          ))}
        </Section>
      </div>
      {trailing && (
        <Section width="fit" height="auto" className="shrink-0">
          {trailing}
        </Section>
      )}
    </Section>
  );
}

/** Items a source shows under All before its title link or View all opens
 * the rest. */
const SECTION_PREVIEW = 9;

interface CatalogItemProps {
  icon: IconFunctionComponent;
  title: string;
  /** Styled parts, such as a colored status, show without a tooltip. */
  description?: string | RichNodes;
  /** Opens the item's page. */
  label: string;
  onOpen: () => void;
  /** The + button of an item the user can install; it opens the page when
   * the item cannot install in one click. */
  add?: { label: string; disabled?: boolean; onClick?: () => void };
}

/** One catalog or installed item: its icon, name, summary and, for an item
 * to install, a + button. */
function CatalogItem({
  icon: Icon,
  title,
  description,
  label,
  onOpen,
  add,
}: CatalogItemProps) {
  return (
    <SelectCard
      padding={2}
      role="button"
      aria-label={label}
      tabIndex={0}
      state="empty"
      onClick={onOpen}
    >
      <Section flexDirection="row" alignItems="center" height="auto" gap={3}>
        <Section width="fit" height="auto" className="shrink-0">
          <Card padding={2} rounding={3} border="solid">
            <Icon size={24} />
          </Card>
        </Section>
        <Section
          gap={0}
          alignItems="stretch"
          height="auto"
          className="min-w-0 flex-1"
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
              <Text as="p" font="secondary-body" color="text-03" maxLines={2}>
                {description}
              </Text>
            )
          )}
        </Section>
        {add && (
          <Section
            width="fit"
            height="auto"
            className="shrink-0"
            onClick={(event) => event.stopPropagation()}
          >
            <Button
              size="sm"
              prominence="tertiary"
              icon={SvgPlus}
              aria-label={add.label}
              tooltip={add.label}
              disabled={add.disabled}
              onClick={add.onClick ?? onOpen}
            />
          </Section>
        )}
      </Section>
    </SelectCard>
  );
}

export interface CatalogCard extends CatalogItemProps {
  id: string;
}

/** Cards under one title: a source to add from, or a group of installed
 * items. */
export interface CatalogGroup {
  title: string;
  items: CatalogCard[];
}

interface CustomizeCatalogProps {
  tab: CustomizeTab;
  query: string;
  onQueryChange: (query: string) => void;
  /** What the user can add, by source, in pill order. */
  available: CatalogGroup[];
  /** What the user installed, by group; `/installed` lists them. */
  installed: CatalogGroup[];
  /** Shown in place of the catalog when nothing is left to add. */
  empty: ReactNode;
  /** A gear to this tab's admin page. */
  adminLink?: boolean;
  controls?: ReactNode;
  /** After the pills, such as a link to manage the sources. */
  trailing?: ReactNode;
  loading?: boolean;
  error?: string | false;
  /** Banners above the catalog and the page's dialogs. */
  children?: ReactNode;
}

/** The Skills, Plugins and Integrations tabs of Customize: the catalog of
 * what to add, by source, or on `/installed` what the user installed, by
 * group. */
export function CustomizeCatalog({
  tab,
  query,
  onQueryChange,
  available,
  installed,
  empty,
  adminLink = false,
  controls,
  trailing,
  loading,
  error,
  children,
}: CustomizeCatalogProps) {
  const t = useTranslations("customize");
  const navigation = useNavigation();
  const showInstalled = usePathname().endsWith("/installed");
  const [chosenSource, setSource] = useState<string | null>(null);
  const [chosenFilter, setFilter] = useState("all");
  const sources = available.filter((group) => group.items.length > 0);
  const groups = installed.filter((group) => group.items.length > 0);
  // A source or group that a search or an install empties shows All, not a
  // blank page.
  const source = sources.some((group) => group.title === chosenSource)
    ? chosenSource
    : null;
  const filter = groups.some((group) => group.title === chosenFilter)
    ? chosenFilter
    : "all";
  const shownGroups = showInstalled
    ? groups.filter((group) => filter === "all" || group.title === filter)
    : sources.filter((group) => source === null || group.title === source);
  return (
    <CustomizeLayout
      tab={tab}
      query={query}
      onQueryChange={onQueryChange}
      loading={loading}
      error={error}
      headerChildren={
        <CatalogPills
          value={source}
          sources={sources.map(({ title }) => ({ value: title, title }))}
          onChange={(next) => {
            setSource(next);
            if (showInstalled) navigation.go(customizeTabHref(tab));
          }}
          // The Installed view opens from View all in the sidebar; there
          // its pill shows where the user is.
          installed={
            showInstalled
              ? t("installed.link", {
                  count: groups.reduce((n, g) => n + g.items.length, 0),
                })
              : undefined
          }
          trailing={trailing}
        />
      }
      controls={
        <>
          {showInstalled && (
            <FilterButton
              value={filter}
              options={[
                { value: "all", title: t("catalog.all") },
                ...groups.map(({ title }) => ({ value: title, title })),
              ]}
              onChange={setFilter}
              label={t("skills.filter.label")}
            />
          )}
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
      {(showInstalled ? groups : sources).length === 0 ? (
        showInstalled ? (
          <Text as="p" font="main-ui-body" color="text-03">
            {t("installed.empty")}
          </Text>
        ) : (
          empty
        )
      ) : (
        shownGroups.map((group) => {
          // Under All, each source's title opens it, and it shows its first
          // items only.
          const preview = !showInstalled && source === null;
          return (
            <Section
              key={group.title}
              gap={2}
              alignItems="stretch"
              height="auto"
              role={showInstalled || preview ? "region" : undefined}
              aria-label={showInstalled || preview ? group.title : undefined}
            >
              {preview ? (
                <Section
                  flexDirection="row"
                  justifyContent="start"
                  height="auto"
                >
                  <TextButton
                    font="heading-section"
                    onClick={() => setSource(group.title)}
                  >
                    {richNodes(
                      <>
                        {group.title}
                        <SvgChevronRight size={16} className="inline ms-1" />
                      </>
                    )}
                  </TextButton>
                </Section>
              ) : (
                showInstalled && (
                  <Text as="h2" font="heading-section" color="text-03">
                    {group.title}
                  </Text>
                )
              )}
              <CardGrid columns="one-to-three" gap={3}>
                {(preview
                  ? group.items.slice(0, SECTION_PREVIEW)
                  : group.items
                ).map((item) => (
                  <CatalogItem key={item.id} {...item} />
                ))}
              </CardGrid>
              {preview && group.items.length > SECTION_PREVIEW && (
                <Section
                  flexDirection="row"
                  justifyContent="start"
                  height="auto"
                >
                  <Button
                    prominence="tertiary"
                    size="sm"
                    rightIcon={SvgArrowRight}
                    onClick={() => setSource(group.title)}
                  >
                    {t("catalog.viewAll", { count: group.items.length })}
                  </Button>
                </Section>
              )}
            </Section>
          );
        })
      )}
    </CustomizeLayout>
  );
}

interface AdminListLayoutProps {
  tab: CustomizeTab;
  icon: IconFunctionComponent;
  description: string | RichStr;
  /** The pills after All. */
  sources: { value: string; title: string }[];
  /** The open source, or null for All. */
  source: string | null;
  onSource: (source: string | null) => void;
  trailing?: ReactNode;
  controls?: ReactNode;
  loading?: boolean;
  error?: string | false;
  testId?: string;
  children: ReactNode;
}

/** An admin Skills, Plugins or Integrations page: the header, All and the
 * sources as pills, then the page's table. */
export function AdminListLayout({
  sources,
  source,
  onSource,
  trailing,
  ...layout
}: AdminListLayoutProps) {
  return (
    <CustomizeLayout
      {...layout}
      headerChildren={
        <CatalogPills
          value={source}
          sources={sources}
          onChange={onSource}
          trailing={trailing}
        />
      }
    />
  );
}

/** Opens a row on a single click only. A row action such as Turn on can
 * leave under the pointer, so the second click of a double-click lands on
 * the row and must not open it. */
export function openOnSingleClick(
  open: () => void
): MouseEventHandler<HTMLElement> {
  return (event) => {
    if (event.detail <= 1) open();
  };
}

interface CustomizeRowActionsProps {
  /** Shown in place of the date while the item is off. */
  turnOn?: { label: string | RichStr; disabled: boolean; onClick: () => void };
  date?: string | null;
  menuLabel: string;
  menu: DropdownMenuItem[];
}

export function CustomizeRowActions({
  turnOn,
  date,
  menuLabel,
  menu,
}: CustomizeRowActionsProps) {
  return (
    <Section
      flexDirection="row"
      justifyContent="end"
      alignItems="center"
      width="auto"
      height="auto"
      gap={1}
      onClick={(event) => event.stopPropagation()}
    >
      {turnOn ? (
        <Button
          size="sm"
          prominence="secondary"
          disabled={turnOn.disabled}
          onClick={turnOn.onClick}
        >
          {turnOn.label}
        </Button>
      ) : (
        date && (
          <Text font="secondary-body" color="text-03" maxLines={1}>
            {date}
          </Text>
        )
      )}
      {menu.length > 0 ? (
        <MoreMenu label={menuLabel} items={menu} />
      ) : (
        <Section width={1.5} height="auto" />
      )}
    </Section>
  );
}

interface FilterButtonProps<T extends string> {
  value: T;
  /** The first option shows everything; the button looks pressed on any other. */
  options: { value: T; title: string }[];
  onChange: (value: T) => void;
  label: string;
}

/** An icon button that opens a menu with one choice of filter. */
export function FilterButton<T extends string>({
  value,
  options,
  onChange,
  label,
}: FilterButtonProps<T>) {
  return (
    <Dropdown align="end" width={60}>
      <Dropdown.Trigger asChild>
        <Button
          prominence="tertiary"
          icon={SvgFilter}
          interaction={value === options[0]?.value ? "rest" : "hover"}
          aria-label={label}
          tooltip={label}
        />
      </Dropdown.Trigger>
      <Dropdown.Data
        label={label}
        items={options.map((option) => ({
          kind: "option" as const,
          value: option.value,
          title: option.title,
        }))}
        value={value}
        onSelect={(selected) => {
          const next = options.find(
            (option) => option.value === selected.value
          );
          if (next) onChange(next.value);
        }}
      />
    </Dropdown>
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
