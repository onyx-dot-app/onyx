import { screen } from "@testing-library/react";

/** The buttons and links of a detail page header's action row, left to
 * right. */
export function headerActions(): HTMLElement[] {
  const row = screen.getByLabelText("admin-page-title").nextElementSibling;
  if (!(row instanceof HTMLElement)) return [];
  return Array.from(row.querySelectorAll<HTMLElement>("button, a"));
}

/** The accessible names of `headerActions`, left to right. */
export function headerActionNames(): string[] {
  return headerActions().map(
    (control) =>
      control.getAttribute("aria-label") ?? control.textContent?.trim() ?? ""
  );
}
