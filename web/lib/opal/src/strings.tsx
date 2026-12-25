"use client";

import { createContext, useContext, type ReactNode } from "react";
import {
  getCurrencyParts,
  type CurrencyParts,
} from "@opal/components/inputs/numbers/input-currency/currency";

/**
 * Labels Opal renders itself. Hosts translate them via `OpalStringsProvider`.
 */
export type OpalStrings = {
  close: string;
  loading: string;
  loadingPage: string;
  /** The Cancel action `SettingsLayouts.Header` renders when `cancel` is set. */
  settingsHeaderCancel: string;
  /** The Cancel button of `ConfirmationModalLayout`, unless `cancelLabel` is set. */
  confirmationModalCancel: string;
  /** `SettingsLayouts.Body`'s error state: a title from the page name, and the description used when the page gives none. */
  settingsBodyErrorTitle: (page: string) => string;
  /** `ErrorState`'s description when the caller gives none. */
  errorStateDescription: string;
  copy: string;
  copied: string;
  copyCode: string;
  clear: string;
  clearFile: string;
  /** InputSingleUpload's placeholder when its caller gives none. */
  inputUploadPlaceholder: string;
  /** InputMultiUpload's placeholder when its caller gives none. */
  inputMultiUploadPlaceholder: string;
  /** InputMultiUpload's copy while files are dragged and it holds none. */
  inputMultiUploadDropToAdd: string;
  /** InputMultiUpload's copy while files are dragged over it and it holds some. */
  inputMultiUploadDropToAddMore: string;
  /** InputSingleUpload's label for a value that was pasted, not uploaded. */
  inputUploadPasted: string;
  /** InputSingleUpload's label for a value set from outside, such as a saved one. */
  inputUploadAttached: string;
  /** InputSingleUpload's copy while a file is dragged and it holds none. */
  inputUploadDropToAdd: string;
  /** InputSingleUpload's copy while a file is dragged over it and it holds one. */
  inputUploadDropToReplace: string;
  /** InputSingleUpload's trailing button, which opens the file picker. */
  inputUploadSelect: string;
  /** InputMultiUpload's trailing button, which opens the file picker. */
  inputMultiUploadSelect: string;
  clearFilter: string;
  date: string;
  dateRange: string;
  dateRangeOneDay: string;
  dateRangeSevenDays: string;
  dateRangeOneMonth: string;
  dateRangeThreeMonths: string;
  dateRangeCustom: string;
  dateRangeAllTime: string;
  dateRangeChooseCustom: string;
  dateRangeCustomRange: (from: string, to: string) => string;
  time: string;
  edit: string;
  /** `Content`'s Save beside a title field opened with `onTitleSave`. */
  contentEditSave: string;
  /** `Content`'s Cancel beside a title field opened with `onTitleSave`. */
  contentEditCancel: string;
  search: string;
  progress: string;
  remove: string;
  removeItem: (title: string) => string;
  showFullMessage: string;
  /** The collapsed toast pile's label, e.g. "+2 more". */
  toastMoreCount: (count: number) => string;
  /** The button beside the toast pile that closes every toast. */
  toastCloseAll: string;
  selectAnOption: string;
  openCalendar: string;
  month: string;
  day: string;
  year: string;
  hours: string;
  minutes: string;
  seconds: string;
  showPassword: string;
  hidePassword: string;
  valueCannotBeRevealed: string;
  scrollTabsLeft: string;
  scrollTabsRight: string;
  collapsibleFold: string;
  collapsibleExpand: string;
  collapsibleFoldSection: (title: string) => string;
  collapsibleExpandSection: (title: string) => string;
  sidebarOpen: string;
  sidebarClose: string;
  dividerViewAll: string;
  contentOptional: string;
  previousPage: string;
  nextPage: string;
  goToPage: string;
  sort: string;
  /** The accessible name of a column header's sort button. */
  sortColumn: (title: string) => string;
  sortBy: string;
  manualOrdering: string;
  sortingOrder: string;
  ascending: string;
  descending: string;
  columns: string;
  shownColumns: string;
  alwaysShown: string;
  dragToReorder: string;
  viewSelected: string;
  deselectAll: string;
  selectAll: string;
  selectRow: string;
  selectItemsToContinue: string;
  selectAnItemToContinue: string;
  singleItemSelected: string;
  selectedItemCount: (count: number) => string;
  /** CharacterCount's text, e.g. "(12/500 characters)". */
  characterCount: (count: number, limit: number) => string;
  /** CharacterCount's message to a screen reader when the text reaches the limit. */
  characterCountLimitReached: (limit: number) => string;
  /** CharacterCount's message to a screen reader when the text is over the limit. */
  characterCountOver: (limit: number) => string;
  /** InputImage's button without an image, and with one; "Edit image" is also a row of its menu. */
  imageUpload: string;
  imageEdit: string;
  /** The text of the button on the image. */
  imageEditButton: string;
  imageReplace: string;
  imageRemove: string;
  /** The name of InputImage's menu. */
  imageOptions: string;
  /** InputImage's toasts: a wrong file type, a file over 10 MB, an image that does not load, a crop that does not save. */
  imageInvalidType: string;
  imageTooLarge: string;
  imageLoadFailed: string;
  imageSaveFailed: string;
  /** InputImage's crop dialog. */
  imageCropTitle: string;
  imageCropDescription: string;
  imageCropArea: string;
  imageZoom: string;
  imageZoomIn: string;
  imageZoomOut: string;
  imageCropReset: string;
  imageCropCancel: string;
  imageCropSave: string;
  /** InputColor's swatch button, which opens the color picker. */
  colorPick: string;
  comboBoxOpen: string;
  comboBoxClose: string;
  comboBoxNoOptions: string;
  comboBoxOtherOptions: string;
  comboBoxCreate: string;
  comboBoxCreateOption: (prefix: string, value: string) => string;
  selectEmptySet: string;
  selectInvalidOption: string;
  selectSearchPlaceholder: string;
  /** The name of an `IconTooltip`, read when it takes focus. */
  iconTooltipLabel: string;
  keyValueKey: string;
  keyValueValue: string;
  keyValueAddLine: string;
  keyValueAddPair: (keyTitle: string, valueTitle: string) => string;
  keyValueEmpty: string;
  keyValueEmptyKey: string;
  keyValueDuplicateKey: string;
  keyValueEmptySummary: (count: number) => string;
  keyValueDuplicateSummary: (count: number) => string;
  keyValueValidationSummary: (count: number) => string;
  keyValueGroup: (keyTitle: string, valueTitle: string) => string;
  keyValueInput: (label: string, index: number) => string;
  keyValuePairFallback: string;
  /** A number field's value outside its range. Either bound may be absent. */
  inputNumberOutOfRange: (
    min: number | undefined,
    max: number | undefined
  ) => string;
  keyValueRemovePair: (label: string, index: number) => string;

  /** Locale digits, no grouping, for the counts Opal renders itself (footer range, page numbers). */
  formatNumber: (value: number) => string;
  /** Inverse of formatNumber for typed input: a whole number in the locale digits (ASCII always accepted), else null. */
  parseNumber: (text: string) => number | null;
  /** InputCurrency: label of the whole field. */
  inputCurrencyAmount: string;
  /** InputCurrency: label of the whole-number segment. */
  inputCurrencyWhole: string;
  /** InputCurrency: label of the fraction segment. */
  inputCurrencyFraction: string;
  /** InputCurrency: how the locale writes amounts in `currency` (an ISO 4217 code). */
  inputCurrencyParts: (currency: string) => CurrencyParts;
  /** Table footer summary, e.g. "Showing 1–10 of 22", as text chunks around the two styled nodes. */
  showing: (range: ReactNode, total: ReactNode) => ReactNode;
  /** Pagination count summary, e.g. "1–10 of 22", same chunk shape as `showing`. */
  rangeOfTotal: (range: ReactNode, total: ReactNode) => ReactNode;
};

export const defaultOpalStrings: OpalStrings = {
  close: "Close",
  loading: "Loading",
  loadingPage: "Loading …",
  settingsHeaderCancel: "Cancel",
  confirmationModalCancel: "Cancel",
  settingsBodyErrorTitle: (page: string) => `${page} failed to load`,
  errorStateDescription: "Something went wrong. Try again in a moment.",
  copy: "Copy",
  copied: "Copied!",
  copyCode: "Copy code",
  clear: "Clear",
  clearFile: "Clear file",
  inputUploadPlaceholder: "Add a file…",
  inputMultiUploadPlaceholder: "Add files…",
  inputMultiUploadDropToAdd: "Drop files here to add",
  inputMultiUploadDropToAddMore: "Drop here to add more files",
  inputUploadPasted: "Pasted text",
  inputUploadAttached: "File attached",
  inputUploadDropToAdd: "Drop file here to add",
  inputUploadDropToReplace: "Drop here to replace file",
  inputUploadSelect: "Select File",
  inputMultiUploadSelect: "Select Files",
  clearFilter: "Clear filter",
  date: "Date",
  dateRange: "Date range",
  dateRangeOneDay: "1D",
  dateRangeSevenDays: "7D",
  dateRangeOneMonth: "1M",
  dateRangeThreeMonths: "3M",
  dateRangeCustom: "Custom",
  dateRangeAllTime: "All Time",
  dateRangeChooseCustom: "Choose a custom range",
  dateRangeCustomRange: (from, to) => `Custom range: ${from} to ${to}`,
  time: "Time",
  edit: "Edit",
  contentEditSave: "Save",
  contentEditCancel: "Cancel",
  search: "Search...",
  progress: "Progress",
  remove: "Remove",
  removeItem: (title) => `Remove ${title}`,
  showFullMessage: "Show the full message",
  toastMoreCount: (count) => `+${count} more`,
  toastCloseAll: "Close All",
  selectAnOption: "Select an option",
  openCalendar: "Open calendar",
  month: "Month",
  day: "Day",
  year: "Year",
  hours: "Hours",
  minutes: "Minutes",
  seconds: "Seconds",
  showPassword: "Show password",
  hidePassword: "Hide password",
  valueCannotBeRevealed: "Value cannot be revealed",
  scrollTabsLeft: "Scroll tabs left",
  scrollTabsRight: "Scroll tabs right",
  collapsibleFold: "Fold",
  collapsibleExpand: "Expand",
  collapsibleFoldSection: (title) => `Fold ${title}`,
  collapsibleExpandSection: (title) => `Expand ${title}`,
  sidebarOpen: "Open Sidebar",
  sidebarClose: "Close Sidebar",
  dividerViewAll: "View All",
  contentOptional: "(Optional)",
  previousPage: "Previous page",
  nextPage: "Next page",
  goToPage: "Go to page",
  sort: "Sort",
  sortColumn: (title) => `Sort by ${title}`,
  sortBy: "Sort by",
  manualOrdering: "Manual Ordering",
  sortingOrder: "Sorting Order",
  ascending: "Ascending",
  descending: "Descending",
  columns: "Columns",
  shownColumns: "Shown Columns",
  alwaysShown: "Always Shown",
  dragToReorder: "Drag to reorder",
  viewSelected: "View selected",
  deselectAll: "Deselect all",
  selectAll: "Select all",
  selectRow: "Select row",
  selectItemsToContinue: "Select items to continue",
  selectAnItemToContinue: "Select an item to continue",
  singleItemSelected: "Item selected",
  selectedItemCount: (count) =>
    `${count} item${count !== 1 ? "s" : ""} selected`,
  characterCount: (count, limit) => `(${count}/${limit} characters)`,
  characterCountLimitReached: (limit) =>
    `The limit of ${limit} characters is reached.`,
  characterCountOver: (limit) =>
    `The text is over the limit of ${limit} characters.`,
  imageUpload: "Upload image",
  imageEdit: "Edit image",
  imageEditButton: "Edit",
  imageReplace: "Replace image",
  imageRemove: "Remove image",
  imageOptions: "Image options",
  imageInvalidType: "Choose a PNG, JPEG, or WebP image.",
  imageTooLarge: "Choose an image of 10 MB or less.",
  imageLoadFailed: "Could not open the image. Try again.",
  imageSaveFailed: "Could not save the image. Try again.",
  imageCropTitle: "Crop image",
  imageCropDescription:
    "Drag or use the arrow keys to reposition. Use the slider or scroll to zoom.",
  imageCropArea: "Crop area",
  imageZoom: "Zoom",
  imageZoomIn: "Zoom in",
  imageZoomOut: "Zoom out",
  imageCropReset: "Reset",
  imageCropCancel: "Cancel",
  imageCropSave: "Save",
  colorPick: "Pick a color",
  comboBoxOpen: "Open dropdown",
  comboBoxClose: "Close dropdown",
  comboBoxNoOptions: "No options found",
  comboBoxOtherOptions: "Other options",
  comboBoxCreate: "Create",
  comboBoxCreateOption: (prefix, value) => `${prefix} "${value}"`,
  selectEmptySet: "No items found",
  selectInvalidOption: "Please select a valid option from the list",
  selectSearchPlaceholder: "Search",
  iconTooltipLabel: "More information",
  keyValueKey: "Key",
  keyValueValue: "Value",
  keyValueAddLine: "Add Line",
  keyValueAddPair: (keyTitle, valueTitle) =>
    `Add ${keyTitle} and ${valueTitle} pair`,
  keyValueEmpty: "No items added yet.",
  keyValueEmptyKey: "Key cannot be empty",
  keyValueDuplicateKey: "Duplicate key",
  keyValueEmptySummary: (count) =>
    count === 1 ? "1 empty key found" : `${count} empty keys found`,
  keyValueDuplicateSummary: (count) =>
    count === 1 ? "1 duplicate key found" : `${count} duplicate keys found`,
  keyValueValidationSummary: (count) =>
    count === 1
      ? "1 validation error found"
      : `${count} validation errors found`,
  keyValueGroup: (keyTitle, valueTitle) =>
    `${keyTitle} and ${valueTitle} pairs`,
  inputNumberOutOfRange: (min, max) =>
    min !== undefined && max !== undefined
      ? `Enter a number from ${min} to ${max}`
      : min !== undefined
        ? `Enter a number of at least ${min}`
        : `Enter a number of at most ${max}`,
  keyValueInput: (label, index) => `${label} ${index}`,
  keyValuePairFallback: "key-value",
  keyValueRemovePair: (label, index) => `Remove ${label} pair ${index}`,
  formatNumber: (value) => String(value),
  parseNumber: (text) => (/^\d+$/.test(text) ? Number(text) : null),
  inputCurrencyAmount: "Amount",
  inputCurrencyWhole: "Whole amount",
  inputCurrencyFraction: "Fractional amount",
  inputCurrencyParts: (currency) => getCurrencyParts("en-US", currency),
  showing: (range, total) => ["Showing ", range, " of ", total],
  rangeOfTotal: (range, total) => [range, " of ", total],
};

const OpalStringsContext = createContext<OpalStrings>(defaultOpalStrings);

interface OpalStringsProviderProps {
  strings: OpalStrings;
  children: ReactNode;
}

export function OpalStringsProvider({
  strings,
  children,
}: OpalStringsProviderProps) {
  return (
    <OpalStringsContext.Provider value={strings}>
      {children}
    </OpalStringsContext.Provider>
  );
}

export function useOpalStrings(): OpalStrings {
  return useContext(OpalStringsContext);
}
