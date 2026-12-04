"use client";

import { useRef } from "react";
import { Card, InputCheckbox, type BadgeProps } from "@opal/components";
import { Hoverable, Interactive } from "@opal/core";
import { ContentAction, InputHorizontal, Section } from "@opal/layouts";
import { CapabilityTags } from "@/lib/languageModels/capabilities";

// The Models section of a provider's setup/edit modal, shared by the LLM and
// voice providers: a tinted card with a header, and a selectable row per model.

// ---------------------------------------------------------------------------
// ModelsCard
// ---------------------------------------------------------------------------

export interface ModelsCardProps {
  title: string;
  description: string;
  /** Beside the header, e.g. Select All. */
  actions?: React.ReactNode;
  /** The rows, and anything around them such as a search field. */
  children: React.ReactNode;
}

/** A covered input group: the card adds the 0.5rem the modal body does not. */
export function ModelsCard({
  title,
  description,
  actions,
  children,
}: ModelsCardProps) {
  return (
    <Card color="background-tint-00" border="none" padding={2}>
      <Section gap={2} alignItems="stretch">
        <InputHorizontal title={title} description={description} center>
          {actions}
        </InputHorizontal>
        {children}
      </Section>
    </Card>
  );
}

// ---------------------------------------------------------------------------
// SelectableModelRow
// ---------------------------------------------------------------------------

export interface SelectableModelRowProps {
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  title: string;
  description?: string;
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
                  aria-label={title}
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
