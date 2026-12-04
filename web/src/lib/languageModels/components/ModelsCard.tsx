"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  Dropdown,
  InputCheckbox,
  InputTypeIn,
  ShadowDiv,
  type BadgeProps,
  type DropdownItem,
} from "@opal/components";
import { Hoverable, Interactive } from "@opal/core";
import { SvgFilter } from "@opal/icons";
import { ContentAction, InputHorizontal, Section } from "@opal/layouts";
import {
  CAPABILITY_ORDER,
  CapabilityTags,
  type Capability,
} from "@/lib/languageModels/capabilities";
import { SearchableListBody } from "@/lib/common/components";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import type { RichStr } from "@opal/types";

// The Models section of a provider's setup/edit modal, shared by the LLM and
// voice providers: a tinted card with a header, and a selectable row per model.

// ---------------------------------------------------------------------------
// ModelsCard
// ---------------------------------------------------------------------------

export interface ModelsCardProps {
  title: string | RichStr;
  description: string | RichStr;
  /** Beside the header, e.g. Select All. */
  actions?: React.ReactNode;
  /** The search field's text. The field always shows. */
  query: string;
  onQueryChange: (query: string) => void;
  /** False when the provider has no models at all. */
  hasModels: boolean;
  /** False when the search or the filters hide every model. */
  hasMatches: boolean;
  /** Under "No models": how to get some. Defaults to the shared hint. */
  emptyDescription?: string | RichStr;
  /** The rows, stacked in a capped scroll area while some model matches. */
  children: React.ReactNode;
  /** Below the rows, shown in every state, e.g. an add-a-model field. */
  footer?: React.ReactNode;
}

/**
 * A covered input group: the card adds the 0.5rem the modal body does not.
 * Its search and its empty states are the app's shared ones, so every
 * provider modal reads the same.
 */
export function ModelsCard({
  title,
  description,
  actions,
  query,
  onQueryChange,
  hasModels,
  hasMatches,
  emptyDescription,
  children,
  footer,
}: ModelsCardProps) {
  const t = useTranslations("admin.languageModels.modals");
  return (
    <Card color="background-tint-00" border="none" padding={2}>
      <Section gap={2} alignItems="stretch">
        <InputHorizontal title={title} description={description} center>
          {actions}
        </InputHorizontal>
        <InputTypeIn
          icon="search"
          clearButton
          placeholder={t("models.search.placeholder")}
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
        />
        <SearchableListBody
          query={query}
          hasMatches={hasMatches}
          item={t("models.item")}
          emptyDescription={
            hasModels
              ? t("models.empty.filteredDescription")
              : (emptyDescription ?? t("models.empty.description"))
          }
          fillPage={false}
        >
          {/* Every Models list scrolls inside the card past the same height.
              The shadows span the card's full width; the rows keep the
              card's inset inside the scroll area. */}
          <ShadowDiv
            containerClassName="-mx-2"
            className="max-h-[32rem] px-2"
            variant={{ top: "shadow", bottom: "mask" }}
          >
            <Section gap={1} alignItems="stretch" height="auto">
              {children}
            </Section>
          </ShadowDiv>
        </SearchableListBody>
        {footer}
      </Section>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// useModelCapabilityFilter
// ---------------------------------------------------------------------------

export interface ModelCapabilityFilter {
  /** Whether a row with these capabilities passes the filter. */
  shows: (capabilities: readonly Capability[]) => boolean;
  /** The filter button for the card's header actions, or null when the rows
   *  have fewer than two capabilities and there is nothing to filter. */
  button: React.ReactNode;
}

/**
 * Filters a Models card's rows by capability. The options are the
 * capabilities the listed rows have; a row passes when it has any checked
 * one, and with none checked every row passes. The button is icon-only, like
 * the other header actions, and keeps its hover look while a filter is on.
 */
export function useModelCapabilityFilter(
  rowCapabilities: readonly (readonly Capability[])[]
): ModelCapabilityFilter {
  const t = useTranslations("admin.languageModels.modals.models.filter");
  const tCapability = useTranslations("common.badges.capabilities");
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const present = new Set(rowCapabilities.flat());
  const options = CAPABILITY_ORDER.filter((capability) =>
    present.has(capability)
  );
  // A capability the rows no longer have no longer filters.
  const active = new Set(options.filter((option) => selected.has(option)));

  function shows(capabilities: readonly Capability[]): boolean {
    return (
      active.size === 0 ||
      capabilities.some((capability) => active.has(capability))
    );
  }

  const items: DropdownItem[] = options.map((capability) => ({
    kind: "option",
    value: capability,
    title: tCapability(capability),
  }));

  const button =
    options.length < 2 ? null : (
      <Dropdown align="end">
        <Dropdown.Trigger asChild>
          <Button
            prominence="tertiary"
            size="md"
            icon={SvgFilter}
            // Unset at rest, so an open list still shows on the button.
            interaction={active.size > 0 ? "hover" : undefined}
            aria-label={t("label")}
            tooltip={t("label")}
          />
        </Dropdown.Trigger>
        <Dropdown.Data
          label={t("label")}
          values={active}
          onSelect={(option) =>
            setSelected((prev) => {
              const next = new Set(prev);
              if (!next.delete(option.value)) next.add(option.value);
              return next;
            })
          }
          items={items}
        />
      </Dropdown>
    );

  return { shows, button };
}

// ---------------------------------------------------------------------------
// SelectableModelRow
// ---------------------------------------------------------------------------

export interface SelectableModelRowProps {
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  title: string | RichStr;
  description?: string | RichStr;
  /** Beside the title, e.g. the default roles the model holds. */
  badge?: BadgeProps[];
  /** On their own line under the title, e.g. capabilities. */
  tags?: BadgeProps[];
  /** The row's `Hoverable` group, for `Hoverable.Item`s in `rightChildren`. */
  hoverGroup: string;
  /** Holds the hover look while something the row opened is open. */
  interaction?: "hover" | "rest";
  rightChildren?: React.ReactNode;
  /** Makes the title renamable inline; null restores the catalog name. */
  onRename?: (value: string | null) => void;
  renameTooltip?: string;
  /** Lets tests and callers find the row by model. */
  modelName?: string;
}

/**
 * One model: a checkbox, its name and description, and its badges. A click
 * anywhere on the row toggles it, except on the controls inside it.
 *
 * The row is a `<div role="button">`, not a `<button>`: it hosts real buttons
 * (rename, settings), and a `<button>` inside a `<button>` is invalid HTML
 * that triggers a React hydration error. It mirrors `LineItemButton`'s
 * internals (Stateful → Container → ContentAction) with a typeless
 * `Interactive.Container`, which renders a `<div>`.
 */
export function SelectableModelRow({
  checked,
  onCheckedChange,
  title,
  description,
  badge,
  tags,
  hoverGroup,
  interaction = "rest",
  rightChildren,
  onRename,
  renameTooltip,
  modelName,
}: SelectableModelRowProps) {
  const toggle = () => onCheckedChange(!checked);
  // A click that blurs and commits an inline rename reaches the row after the
  // edit input unmounts, so the input's presence is sampled at pointerdown.
  const renamingAtPointerDown = useRef(false);
  // Clicks on the row's own controls, including ones the browser synthesizes
  // from Enter, must not toggle the model.
  const toggleFromRow = (e: React.MouseEvent) => {
    if (renamingAtPointerDown.current) return;
    const interactive =
      e.target instanceof Element &&
      e.target.closest(
        // The checkbox toggles through its own onCheckedChange.
        'button, input, textarea, [contenteditable="true"], [role="checkbox"]'
      );
    if (interactive) return;
    toggle();
  };

  return (
    <Hoverable.Root
      group={hoverGroup}
      interaction={interaction}
      data-model-name={modelName}
    >
      <Interactive.Stateful
        variant="select-heavy"
        state={checked ? "selected" : "empty"}
        onPointerDownCapture={(e: React.PointerEvent) => {
          // Scoped to the title row: the checkbox also owns a hidden input.
          renamingAtPointerDown.current =
            e.currentTarget.querySelector(".opal-content-title-row input") !=
            null;
        }}
        onClick={toggleFromRow}
        role="button"
        tabIndex={0}
        onKeyDown={(e: React.KeyboardEvent) => {
          // Only the row itself. React bubbles events from portaled children
          // too, so a key inside a popover the row opened would toggle it.
          if (e.target !== e.currentTarget) return;
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            toggle();
          }
        }}
      >
        <Interactive.Container width="full" size="fit" rounding={3}>
          <Section alignItems="stretch" height="auto" padding={1.5} gap={0.5}>
            <ContentAction
              font="main-ui-action"
              color="interactive"
              icon={() => (
                <InputCheckbox
                  // Names the checkbox by its model, for assistive tech.
                  aria-label={toPlainString(title)}
                  checked={checked}
                  onCheckedChange={onCheckedChange}
                />
              )}
              title={title}
              description={description}
              badge={badge}
              rightChildren={rightChildren}
              editable={onRename !== undefined}
              editTooltip={renameTooltip}
              onTitleChange={
                onRename
                  ? (newTitle: string) => onRename(newTitle || null)
                  : undefined
              }
              padding={0}
            />
            {tags && <CapabilityTags badges={tags} />}
          </Section>
        </Interactive.Container>
      </Interactive.Stateful>
    </Hoverable.Root>
  );
}
