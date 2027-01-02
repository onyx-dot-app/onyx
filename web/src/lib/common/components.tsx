"use client";

import { useTranslations } from "next-intl";
import { InputTypeIn, Text } from "@opal/components";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import type { RichStr } from "@opal/types";
import { escapeMarkdown, markdown } from "@opal/utils";
import { IllustrationContent, PageCenter } from "@opal/layouts";
import SvgNoResult from "@opal/illustrations/no-result";
import SvgEmpty from "@opal/illustrations/empty";
import SvgDisconnected from "@opal/illustrations/disconnected";
import type { UseSearchableGridReturn } from "@opal/hooks";

// Stands in for the subject while the translated sentence is built, so a
// markdown subject can be put back in without the sentence's own text being
// read as markdown.
const SUBJECT = "\u0000";

/**
 * A title that names its subject: plain when the subject is plain, else
 * markdown with the subject kept as given and the rest escaped.
 */
function titleWithSubject(
  item: string | RichStr,
  build: (subject: string) => string
): string | RichStr {
  if (typeof item === "string") return build(item);
  return markdown(
    build(SUBJECT)
      .split(SUBJECT)
      .map((part) => escapeMarkdown(part))
      .join(item.raw)
  );
}

/** The quiet empty state: one muted, centered line with no graphic, for a
 *  list inside a form or card. */
function QuietState({ text }: { text: string | RichStr }) {
  return (
    <div className="py-6 text-center">
      <Text as="p" font="secondary-body" color="text-03">
        {text}
      </Text>
    </div>
  );
}

export interface NoResultsProps {
  /** What the list holds, as a plural noun ("agents"): "No agents found". */
  item?: string | RichStr;
  /**
   * Fills the page body (`PageCenter`). Pass false to render in place, e.g.
   * inside a card. @default true
   */
  fillPage?: boolean;
  /** One muted line instead of the illustration. @default false */
  quiet?: boolean;
}

/**
 * A list whose search or filters match nothing. While the search field holds
 * text, show it even when the list has no items at all; otherwise use
 * `NoItems` for an empty list.
 */
export function NoResults({
  item,
  fillPage = true,
  quiet = false,
}: NoResultsProps) {
  const t = useTranslations("common.states.noResults");
  if (quiet) return <QuietState text={t("description")} />;
  const content = (
    <IllustrationContent
      illustration={SvgNoResult}
      title={
        item === undefined
          ? t("title")
          : titleWithSubject(item, (subject) =>
              t("itemTitle", { item: subject })
            )
      }
      description={t("description")}
    />
  );
  return fillPage ? <PageCenter>{content}</PageCenter> : content;
}

export interface NoItemsProps {
  /** What the list holds, as a plural noun ("agents"): "No agents". */
  item?: string | RichStr;
  /** Below the title: what the list would hold, or how to add the first item. */
  description: string | RichStr;
  /**
   * Fills the page body (`PageCenter`). Pass false to render in place, e.g.
   * inside a card. @default true
   */
  fillPage?: boolean;
  /** Only the description, as one muted line. @default false */
  quiet?: boolean;
}

/** A list with no items at all, and no search typed. */
export function NoItems({
  item,
  description,
  fillPage = true,
  quiet = false,
}: NoItemsProps) {
  const t = useTranslations("common.states.noItems");
  if (quiet) return <QuietState text={description} />;
  const content = (
    <IllustrationContent
      illustration={SvgEmpty}
      title={
        item === undefined
          ? t("title")
          : titleWithSubject(item, (subject) =>
              t("itemTitle", { item: subject })
            )
      }
      description={description}
    />
  );
  return fillPage ? <PageCenter>{content}</PageCenter> : content;
}

export interface LoadFailedProps {
  /** What did not load, as the page names it: "reports", "users". */
  item?: string | RichStr;
  /**
   * Centers the state in the page. Pass `false` when it sits under other
   * content. @default true
   */
  fillPage?: boolean;
}

/** A list that the page could not get from the server. */
export function LoadFailed({ item, fillPage = true }: LoadFailedProps) {
  const t = useTranslations("common.states.loadFailed");
  const content = (
    <IllustrationContent
      illustration={SvgDisconnected}
      title={
        item === undefined
          ? t("title")
          : titleWithSubject(item, (subject) =>
              t("itemTitle", { item: subject })
            )
      }
      description={t("description")}
    />
  );
  return fillPage ? <PageCenter>{content}</PageCenter> : content;
}

export interface GridSearchInputProps {
  /** From `useSearchableGrid`, which owns the keyboard behavior. */
  search: UseSearchableGridReturn;
  value: string;
  onChange: (value: string) => void;
  /**
   * What the grid holds, as a plural noun, for the placeholder: 'Search
   * agents or press "/" to focus...'. A placeholder shows plain text only, so
   * a markdown item contributes its text without the markup.
   */
  item?: string | RichStr;
  /** The field's accessible name. @default the placeholder */
  label?: string;
  /** `"internal"` for a field inside a card, beside the card's action. */
  variant?: "internal";
}

/**
 * The search field of a searchable grid: focused on mount and on "/", linked
 * to the grid by the arrow keys (`useSearchableGrid`), with a clear (×) button
 * while it holds text.
 */
function useGridSearchPlaceholder(item: string | RichStr | undefined) {
  const t = useTranslations("common.gridSearch");
  return item === undefined
    ? t("placeholder")
    : t("itemPlaceholder", { item: toPlainString(item) });
}

export interface GridSearchInputFrameProps {
  /** As on `GridSearchInput`. */
  item?: string | RichStr;
}

/**
 * The search field as it looks before its page loads: the same field, with
 * no behavior. For a loader that shows the page's header ahead of the page,
 * so the header does not change when the page comes.
 */
export function GridSearchInputFrame({ item }: GridSearchInputFrameProps) {
  const placeholder = useGridSearchPlaceholder(item);
  return (
    <InputTypeIn
      icon="search"
      placeholder={placeholder}
      value=""
      readOnly
      tabIndex={-1}
      onChange={() => {}}
    />
  );
}

export function GridSearchInput({
  search,
  value,
  onChange,
  item,
  label,
  variant,
}: GridSearchInputProps) {
  const { inputRef, onSearchKeyDown } = search;
  const placeholder = useGridSearchPlaceholder(item);
  return (
    <InputTypeIn
      ref={inputRef}
      icon="search"
      variant={variant}
      clearButton
      placeholder={placeholder}
      aria-label={label}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      onKeyDown={onSearchKeyDown}
    />
  );
}

export interface SearchableListBodyProps {
  /** The search field's text, as typed. */
  query: string;
  /** Whether any item passes the search and the filters. */
  hasMatches: boolean;
  /** What the list holds, as a plural noun ("agents"). */
  item?: string | RichStr;
  /**
   * Under `NoItems` when nothing shows and no search is typed: how to add the
   * first item, or, when filters hide the items, that they do.
   */
  emptyDescription: string | RichStr;
  /** As on `NoItems` / `NoResults`. @default true */
  fillPage?: boolean;
  /** As on `NoItems` / `NoResults`. @default false */
  quiet?: boolean;
  /** The items, shown while some item matches. */
  children: React.ReactNode;
}

/**
 * The body of a searchable list. A typed search that matches nothing shows
 * `NoResults`, even when the list has no items at all: that is what the
 * user just asked. With no search typed, an empty result shows `NoItems`.
 */
export function SearchableListBody({
  query,
  hasMatches,
  item,
  emptyDescription,
  fillPage,
  quiet,
  children,
}: SearchableListBodyProps) {
  if (hasMatches) return <>{children}</>;
  if (query.trim() !== "")
    return <NoResults item={item} fillPage={fillPage} quiet={quiet} />;
  return (
    <NoItems
      item={item}
      description={emptyDescription}
      fillPage={fillPage}
      quiet={quiet}
    />
  );
}
