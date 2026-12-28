import type { RichNodes, RichStr } from "@opal/types";
import type { IconFunctionComponent } from "@opal/types";
import type { BadgeProps } from "@opal/components/badge/components";
import type { InputTypeInTagProps } from "@opal/components/inputs/texts/input-type-in-tag/components";

/**
 * A clickable row. `title`, `description`, `suffix` and `icon` match
 * `Content`'s props.
 */
export type SelectOption = {
  value: string;
  title: string;
  /** Further text a search matches, such as an identifier the title prettifies. */
  keywords?: string[];
  /** Below the title. `richNodes()` puts elements here, such as badges. */
  description?: string | RichStr | RichNodes;
  /** Muted text beside the title in the list, like "(Default)". */
  suffix?: string;
  /** Muted note at the end of the row, like what is already set for it. */
  info?: string | RichStr | RichNodes;
  icon?: IconFunctionComponent;
  disabled?: boolean;
  /** Badges beside the title, like a plan badge, in order. */
  tag?: BadgeProps | BadgeProps[];
  /** Hover text on the row, for the reason it is disabled. Accepts markdown. */
  tooltip?: string | RichStr;
  /** Makes the row a link: picking it follows `href` instead of selecting it. */
  href?: string;
};

/**
 * A divider with the rows under it, like an `<optgroup>`. A separator line
 * sits above it, carrying `title` when there is one. Dividers render in
 * order; a divider whose options all filter out disappears with its line,
 * so nothing dangles.
 *
 * A titled divider may be `foldable`: its rows fold behind the title. It
 * starts closed unless it holds the selection, opens while a search is on,
 * and a click on the title toggles it either way.
 */
export type SelectDivider =
  | { title: string; options: SelectOption[]; foldable?: boolean }
  | { title?: undefined; options: SelectOption[]; foldable?: never };

/**
 * The set: loose options and dividers in any order, like `<option>`s beside
 * `<optgroup>`s. A loose option renders as a plain row; a run of them after
 * a divider gets a plain line above it.
 */
export type SelectOptions = (SelectOption | SelectDivider)[];

/**
 * The family's trigger axis, internal to the two implementations. A
 * `"type-in"` trigger is a text input whose text filters the set (the
 * ComboBoxes); a `"button"` trigger has nothing to type and is pressed to
 * open the full set, like a native `<select>` (the Selects).
 */
export type FieldTrigger = "type-in" | "button";

type InputSingleBaseProps = Omit<
  React.InputHTMLAttributes<HTMLInputElement>,
  "onChange" | "value" | "placeholder" | "readOnly" | "size"
> & {
  /** The set: loose options and titled dividers, in order. */
  options: SelectOptions;
  /** Current value */
  value: string;
  /** Called when an option is selected from the dropdown (and on a create-row commit). */
  onValueChange?: (value: string) => void;
  /** Disabled state */
  disabled?: boolean;
  /**
   * Work behind the field is running, such as saving a pick. A spinner shows
   * beside the chevron; the field stays fully usable, so the caller decides
   * what a pick made meanwhile does.
   */
  loading?: boolean;
  /**
   * Keeps the field on in a readable read-only region, for a filter that only
   * changes what is shown.
   */
  readingAid?: boolean;
  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
  /** External error state - overrides internal validation */
  isError?: boolean;
  /** Optional name for the field (for accessibility) */
  name?: string;
  /** The field's accessible name, such as its row title. Defaults to `placeholder`. */
  "aria-label"?: string;
  /** Right content slot for custom UI elements (e.g., refresh button) */
  rightChildren?: React.ReactNode;
  /** Max height of the dropdown in CSS units. Defaults to "15rem". */
  dropdownMaxHeight?: string;
};

/**
 * `InputSingleComboBox`: a text input whose text filters the set. It takes
 * no `defaultOption`: a default would pre-fill the filter with a label the
 * user never chose, so the opened list would show only that row.
 */
export type InputSingleComboBoxProps = InputSingleBaseProps & {
  /**
   * Set openness: `"closed"` (default) permits only option values; `"open"`
   * also commits raw text via the create row.
   */
  mode?: "closed" | "open";
  /** Change handler (React event style) - called on every keystroke. */
  onChange?: (e: React.ChangeEvent<HTMLInputElement>) => void;
  /** Callback to handle validation errors - integrates with form libraries. */
  onValidationError?: (errorMessage: string | null) => void;
  /** Left search icon. */
  searchIcon?: boolean;
  /** Label for the separator between matched and unmatched options. */
  separatorLabel?: string;
  /**
   * When true, keep non-matching options visible under a separator while
   * searching. Defaults to false so search results are strictly filtered.
   */
  showOtherOptions?: boolean;
  defaultOption?: never;
  search?: never;
  onSearchChange?: never;
  onReachEnd?: never;
  emptyText?: never;
  /** Trigger placeholder. */
  placeholder: string;
};

/**
 * `InputSingleSelect`: nothing to type; the trigger is pressed to open the
 * full set, like a native `<select>`. With a `defaultOption` it never reads
 * as empty: an empty `value` resolves to it and re-picking the selected
 * option does nothing.
 */
export type InputSingleSelectProps = InputSingleBaseProps & {
  mode?: never;
  onChange?: never;
  onValidationError?: never;
  searchIcon?: never;
  separatorLabel?: never;
  showOtherOptions?: never;
  /** The option value an empty `value` resolves to. Must be in the set. */
  defaultOption?: string;
  /**
   * A search field at the top of the list filters the rows by title or
   * value. It takes focus when the list opens; Escape and Tab hand focus
   * back to the trigger.
   */
  search?: boolean;
  /** The search text as it changes, `""` when the list closes, for callers
   *  that fetch matches the set lacks. Stable: it is an effect dependency. */
  onSearchChange?: (query: string) => void;
  /** The rows scrolled near their end. `shown` is the rows on show, a folded
   *  group's rows left out, so a caller pages in only what is being read. */
  onReachEnd?: (shown: SelectOption[]) => void;
  /** What the open list says when it has no options at all, e.g. why. Opal's
   *  own text when left out. */
  emptyText?: string | RichStr;
  /**
   * Shown while empty, and the field's accessible name when `aria-label` is
   * unset, so it is required even with a `defaultOption` that keeps the
   * trigger filled.
   */
  placeholder: string;
};

/** The internal single implementation: either public prop set plus its trigger. */
export type SingleSelectFieldProps =
  | (InputSingleComboBoxProps & { trigger: "type-in" })
  | (InputSingleSelectProps & { trigger: "button" });

type InputMultiBaseProps = Omit<
  InputTypeInTagProps,
  "value" | "onChange" | "onAdd"
> & {
  /**
   * The selectable set: loose options and titled dividers, in order.
   * Convention: a chosen option becomes a tag whose `id` is the option's
   * `value`, so the dropdown can show it selected and toggle it off.
   */
  options: SelectOptions;
  /**
   * Keeps the field on in a readable read-only region, for a filter that only
   * changes what is shown.
   */
  readingAid?: boolean;
  /**
   * Called when a dropdown option is chosen. Choosing an already-selected
   * option calls `onRemoveTag(option.value)` instead — one removal path.
   */
  onSelectOption: (option: SelectOption) => void;
  /** Max height of the dropdown in CSS units. Defaults to "15rem". */
  dropdownMaxHeight?: string;
  /**
   * Show the chosen options as chips in the field. `false` keeps them only as
   * selected rows in the list, for a caller that lists them elsewhere.
   * @default true
   */
  showTags?: boolean;
};

/** `InputMultiComboBox`: chips beside a text input whose text filters the set. */
export type InputMultiComboBoxProps = InputMultiBaseProps & {
  search?: never;
  /**
   * Set openness:
   * - "closed" (default): only options can be chosen; typing filters.
   * - "open": typing filters AND the raw text commits via the create row.
   */
  mode?: "closed" | "open";
  /** Controlled filter text. */
  value: string;
  onChange: (value: string) => void;
  /** Called with the trimmed text on a create-row commit (`mode="open"`). */
  onAdd: (value: string) => void;
};

/**
 * `InputMultiSelect`: the chips are the whole field, a focusable combobox
 * element takes the keyboard, and the list always shows the full set.
 */
export type InputMultiSelectProps = InputMultiBaseProps & {
  /** Names the combobox element, which has no text input to inherit one. */
  placeholder: string;
  /** A search field at the top of the list filters the rows. */
  search?: boolean;
  mode?: never;
  value?: never;
  onChange?: never;
  onAdd?: never;
};

/** The internal multi implementation: either public prop set plus its trigger. */
export type MultiSelectFieldProps =
  | (InputMultiComboBoxProps & { trigger: "type-in" })
  | (InputMultiSelectProps & { trigger: "button" });
