"use client";

import type { ComponentProps, ReactNode } from "react";
import type { Route } from "next";
import { useTranslations } from "next-intl";
import { Button, InputTypeIn, Text } from "@opal/components";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import type { RichStr } from "@opal/types";
import { escapeMarkdown, markdown } from "@opal/utils";
import { IllustrationContent, PageCenter, Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import type { IconFunctionComponent } from "@opal/types";
import SvgNoResult from "@opal/illustrations/no-result";
import SvgEmpty from "@opal/illustrations/empty";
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

/**
 * The illustrated state, with `action` under it when given. `fill` centers it
 * in the page body, fills its parent's height, or renders it in place.
 */
function IllustratedState({
  content,
  action,
  fill,
  gap = 1,
  testId,
}: {
  content: ReactNode;
  action: ReactNode;
  fill: "page" | "parent" | "none";
  gap?: ComponentProps<typeof Section>["gap"];
  testId?: string;
}) {
  if (fill === "parent")
    return (
      <Section height="full" gap={gap} data-testid={testId}>
        {content}
        {action}
      </Section>
    );
  const body = action ? (
    <Section gap={gap} height="auto">
      {content}
      {action}
    </Section>
  ) : (
    content
  );
  return fill === "page" ? <PageCenter>{body}</PageCenter> : body;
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
  /** Replaces the title that `item` builds. */
  title?: string | RichStr;
  /** Replaces the default description. */
  description?: string | RichStr;
  /** Under the message, such as a button that widens the search. Not shown when `quiet`. */
  action?: ReactNode;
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
  title,
  description,
  action,
  fillPage = true,
  quiet = false,
}: NoResultsProps) {
  const t = useTranslations("common.states.noResults");
  const text = description ?? t("description");
  if (quiet) return <QuietState text={text} />;
  return (
    <IllustratedState
      content={
        <IllustrationContent
          illustration={SvgNoResult}
          title={
            title ??
            (item === undefined
              ? t("title")
              : titleWithSubject(item, (subject) =>
                  t("itemTitle", { item: subject })
                ))
          }
          description={text}
        />
      }
      action={action}
      fill={fillPage ? "page" : "none"}
    />
  );
}

export interface NoItemsProps {
  /** What the list holds, as a plural noun ("agents"): "No agents". */
  item?: string | RichStr;
  /** Replaces the title that `item` builds. */
  title?: string | RichStr;
  /** Below the title: what the list would hold, or how to add the first item. */
  description?: string | RichStr;
  /** Under the message, such as a button that adds the first item. Not shown when `quiet`. */
  action?: ReactNode;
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
  title,
  description,
  action,
  fillPage = true,
  quiet = false,
}: NoItemsProps) {
  const t = useTranslations("common.states.noItems");
  const heading =
    title ??
    (item === undefined
      ? t("title")
      : titleWithSubject(item, (subject) => t("itemTitle", { item: subject })));
  if (quiet) return <QuietState text={description ?? heading} />;
  return (
    <IllustratedState
      content={
        <IllustrationContent
          illustration={SvgEmpty}
          title={heading}
          description={description}
        />
      }
      action={action}
      fill={fillPage ? "page" : "none"}
    />
  );
}

export interface MissingStateProps<T extends string> {
  /** @default the no-result illustration */
  illustration?: IconFunctionComponent;
  title: string | RichStr;
  description: string | RichStr;
  /** A way out, under the message. */
  action?: { label: string; href: Route<T> };
  /** @default 1 */
  gap?: ComponentProps<typeof Section>["gap"];
  testId?: string;
}

/** A page or item that is not there, with an optional way out. Fills its parent's height. */
export function MissingState<T extends string>({
  illustration = SvgNoResult,
  title,
  description,
  action,
  gap = 1,
  testId,
}: MissingStateProps<T>) {
  const navigation = useNavigation();
  return (
    <IllustratedState
      content={
        <IllustrationContent
          illustration={illustration}
          title={title}
          description={description}
        />
      }
      action={
        action && (
          <Button prominence="secondary" {...navigation.linkTo(action.href)}>
            {action.label}
          </Button>
        )
      }
      fill="parent"
      gap={gap}
      testId={testId}
    />
  );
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
}: GridSearchInputProps) {
  const { inputRef, onSearchKeyDown } = search;
  const placeholder = useGridSearchPlaceholder(item);
  return (
    <InputTypeIn
      ref={inputRef}
      icon="search"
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
