import type React from "react";

const SPACE_CANCELED = "rowSpaceCanceled";

function handleRowKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
  if (e.target !== e.currentTarget) return;
  if (e.key === "Enter") {
    e.preventDefault();
    e.currentTarget.click();
  } else if (e.key === " ") {
    e.preventDefault();
    delete e.currentTarget.dataset[SPACE_CANCELED];
  }
}

function handleRowKeyUp(e: React.KeyboardEvent<HTMLDivElement>) {
  if (e.target !== e.currentTarget) return;
  if (e.key === " ") {
    e.preventDefault();
    if (e.currentTarget.dataset[SPACE_CANCELED]) {
      delete e.currentTarget.dataset[SPACE_CANCELED];
      return;
    }
    e.currentTarget.click();
  }
}

function composeKeyHandler(
  caller: React.KeyboardEventHandler<HTMLDivElement> | undefined,
  row: React.KeyboardEventHandler<HTMLDivElement>
): React.KeyboardEventHandler<HTMLDivElement> {
  if (!caller) return row;
  return (e) => {
    caller(e);
    if (e.defaultPrevented) {
      if (e.key === " " && e.type === "keydown") {
        e.currentTarget.dataset[SPACE_CANCELED] = "true";
      }
      return;
    }
    row(e);
  };
}

const NESTED_INTERACTIVE_SELECTOR =
  "button, a, input, textarea, select, label, " +
  '[role="button"], [role="checkbox"], [contenteditable="true"]';

function guardNestedInteractiveClick(
  onClick: React.MouseEventHandler<HTMLElement> | undefined
): React.MouseEventHandler<HTMLElement> | undefined {
  if (!onClick) return undefined;
  return (e) => {
    const nested = (e.target as HTMLElement).closest(
      NESTED_INTERACTIVE_SELECTOR
    );
    if (nested && nested !== e.currentTarget) {
      if (e.currentTarget instanceof HTMLAnchorElement) {
        e.preventDefault();
      }
      return;
    }
    onClick(e);
  };
}

export {
  handleRowKeyDown,
  handleRowKeyUp,
  composeKeyHandler,
  guardNestedInteractiveClick,
};
