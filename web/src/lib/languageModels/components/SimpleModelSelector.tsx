"use client";

import type { IconFunctionComponent, RichStr } from "@opal/types";
import { SvgSparkle } from "@opal/icons";
import { useProviderNames } from "@/lib/languageModels/useProviderNames";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useLatestAction } from "@opal/hooks";
import {
  InputSingleSelect,
  type InputSingleSelectProps,
} from "@opal/components";
import type {
  SelectOption,
  SelectOptions,
} from "@opal/components/inputs/dropdowns/types";
import { optionMatchesSearch } from "@opal/components/dropdown/model";
import {
  buildModelSelectOptions,
  fromSelectValue,
  hasModelCapability,
  toSelectValue,
} from "@/lib/languageModels/options";
import { getModelIcon } from "@/lib/languageModels/utils";
import type {
  ModelOptionProvider,
  ModelPaging,
} from "@/lib/languageModels/types";
import {
  CAPABILITY_ORDER,
  CapabilityBadges,
  type Capability,
  type ModelCapability,
} from "@/lib/languageModels/capabilities";
import { richNodes } from "@opal/utils";

/** The select value of the Global Default row; `fromSelectValue` reads it as null. */
const GLOBAL_DEFAULT_SELECT_VALUE = "global-default";

/** Prefixes a decision-section row's select value, so a model listed among
 *  both decision and language models has two distinct rows. */
const DECISION_SELECT_PREFIX = "decision:";

/** Stable, so the default does not rebuild the options on every render. */
const DEFAULT_CAPABILITIES: readonly ModelCapability[] = ["chat"];
const DECISION_CAPABILITIES: readonly ModelCapability[] = ["decision"];

/** A keystroke storm settles before a search leaves for the server. */
export const SERVER_SEARCH_DEBOUNCE_MS = 300;

/**
 * True when a loaded row matches the query. A provider title match does not
 * count: it shows only that provider's loaded rows, so the server is still
 * asked for the rest.
 */
function hasLoadedMatch(options: SelectOptions, query: string): boolean {
  const term = query.toLowerCase();
  return options.some((item) =>
    "options" in item
      ? item.options.some((opt) => optionMatchesSearch(opt, term))
      : optionMatchesSearch(item, term)
  );
}

function hasOptionValue(options: SelectOptions, value: string): boolean {
  return options.some((item) =>
    "options" in item
      ? item.options.some((opt) => opt.value === value)
      : item.value === value
  );
}

export interface GlobalDefaultRow {
  /** The row's title, when "Global Default" is not the right name. */
  label?: string;
  /** The model null resolves to, shown under the row's title. */
  description?: string | RichStr | null;
  /**
   * The row's icon. A null that turns a feature off uses `SvgSlash` with a
   * "Disable {feature}" label and no description.
   */
  icon?: IconFunctionComponent;
}

/** Applies `edit` to each row, in and out of dividers. */
function mapRows(
  options: SelectOptions,
  edit: (row: SelectOption) => SelectOption
): SelectOptions {
  return options.map((option) =>
    "options" in option
      ? { ...option, options: option.options.map(edit) }
      : edit(option)
  );
}

/** The Auto row: the admin's router model, shown as "Auto Model". */
/** Loose rows go under an untitled divider, so a line separates them. */
function wrapLoose(options: SelectOptions): SelectOptions {
  const loose = options.filter(
    (option): option is SelectOption => !("options" in option)
  );
  return loose.length === options.length ? [{ options: loose }] : options;
}

export interface AutoOptionRow {
  /** The router model the row stands for; picking it emits this id. */
  modelConfigurationId: number;
  /** Plain text: it is also the closed select's value and a search key. */
  label: string;
  description?: string | RichStr;
}

export interface DecisionSection {
  /** The section's divider title. */
  title: string;
  providers: ModelOptionProvider[];
  /** True when `value` is one of this section's models. */
  selected: boolean;
  /** Called instead of `onChange` when a row of this section is picked.
   *  A returned promise queues later picks, as `onChange`'s does. */
  onChange: (modelConfigurationId: number) => void | Promise<void>;
}

/** What `onChange` emits: only a nullable selector can emit null. */
type EmittedModelConfigurationId<Nullable extends boolean> =
  Nullable extends true ? number | null : number;

export interface SimpleModelSelectorProps<Nullable extends boolean = false> {
  /**
   * Offer models with any of these capabilities: `["chat"]` (the default)
   * for a setting that needs a model to chat with, `["vision"]` for one that
   * reads images, `["decision"]` for decisions, `["image"]` for image
   * generation. An image model is listed only when `providers` carries it,
   * i.e. a listing fetched with `include_image_gen`.
   */
  capabilities?: readonly ModelCapability[];
  providers: ModelOptionProvider[];
  /** The chosen model configuration id; null shows the placeholder. */
  value: number | null;
  /**
   * Called with the picked model. Return the save's promise: until it
   * settles the select shows a spinner; a pick made meanwhile waits for it,
   * and only the latest waiting pick is saved, so saves never overlap.
   */
  onChange: (
    modelConfigurationId: EmittedModelConfigurationId<Nullable>
  ) => void | Promise<void>;
  /**
   * When true, null is a real state the user can return to: re-picking the
   * chosen model clears it. Otherwise a chosen model is a floor, a re-pick
   * does nothing, and `onChange` never emits null.
   */
  nullable?: Nullable;
  /**
   * Group models under a foldable divider per provider. Pass
   * `!settings.hide_provider_grouping` to honour the admin setting. A
   * single provider always renders flat.
   */
  grouped?: boolean;
  /**
   * A first row, "Global Default", that stands for null, for pickers
   * where nothing chosen falls back to the workspace default. The row is
   * what null shows as, so the select never reads as empty and re-picking
   * it is a no-op; picking a model then the row emits null. Needs
   * `nullable`.
   */
  globalDefault?: Nullable extends true ? GlobalDefaultRow : never;
  /**
   * Picking the Global Default row emits null even while `value` is null,
   * for a row that is an action rather than the current state (e.g.
   * "Disable Auto Mode" while Auto Mode is on without a router).
   */
  emitNullWhenEmpty?: Nullable extends true ? boolean : never;
  /**
   * An Auto row at the top, with the sparkle icon, standing for the router
   * model. The router's own row is left out so it is not listed twice.
   */
  autoOption?: AutoOptionRow;
  disabled?: boolean;
  /**
   * Error chrome, e.g. while the models failed to load. Left undefined, the
   * select flags a value outside its options itself; false turns that off.
   */
  isError?: boolean;
  placeholder?: InputSingleSelectProps["placeholder"];
  "aria-label"?: InputSingleSelectProps["aria-label"];
  /** Pages a truncated listing in: the end of the list loads more models,
   *  and a search no loaded model matches asks the server. */
  modelPaging?: ModelPaging;
  /** The select input's id, so a `<label htmlFor>` (`withLabel="<id>"`) opens it. */
  id?: string;
  /**
   * Decision models in their own section above `providers`, for a setting
   * that takes either kind. A model can be in both lists; each copy is its
   * own row with its own callback.
   */
  decisionSection?: DecisionSection;
  /**
   * The row for `value` while the listing has not loaded that model, e.g. a
   * saved choice past the first page, so the select shows its name instead
   * of an invalid value. Ignored once the model loads.
   */
  selectedFallback?: SelectOption;
}

/**
 * A form select over model configurations, the plain counterpart of the
 * chat `ModelSelector`: an `InputSingleSelect` with a search field,
 * providers as foldable dividers and each model a row with its icon. No
 * per-model settings, and nothing chosen shows the placeholder rather than
 * a fallback.
 */
export default function SimpleModelSelector<Nullable extends boolean = false>({
  providers,
  value,
  onChange,
  nullable,
  grouped = true,
  capabilities = DEFAULT_CAPABILITIES,
  globalDefault,
  emitNullWhenEmpty,
  autoOption,
  disabled,
  isError,
  placeholder,
  "aria-label": ariaLabel,
  modelPaging,
  id,
  decisionSection,
  selectedFallback,
}: SimpleModelSelectorProps<Nullable>) {
  const t = useTranslations("common.modelSelectors");
  const providerNames = useProviderNames();
  // Every pick runs through one queue: saves never overlap, and a pick made
  // while one runs replaces any older pick still waiting. The select stays
  // usable meanwhile and shows the latest pick until its save settles.
  const pick = useLatestAction(async (save: () => void | Promise<void>) => {
    try {
      await save();
    } catch (error) {
      console.error(error);
    }
  });
  const [latestPick, setLatestPick] = useState<string | null>(null);
  const decisionTitle = decisionSection?.title;
  const decisionProviders = decisionSection?.providers;
  const decisionRows = useMemo(
    (): SelectOption[] =>
      decisionProviders
        ? buildModelSelectOptions(decisionProviders, {
            grouped: false,
            providerNames,
            capabilities: DECISION_CAPABILITIES,
          }).flatMap((option): SelectOption[] =>
            "options" in option
              ? []
              : [{ ...option, value: DECISION_SELECT_PREFIX + option.value }]
          )
        : [],
    [decisionProviders, providerNames]
  );
  // Under a decision section, a lone provider keeps its header so its rows
  // are not read as part of that section.
  const hasDecisionRows = decisionRows.length > 0;
  const models = useMemo(
    () =>
      buildModelSelectOptions(providers, {
        grouped,
        providerNames,
        labelSingleGroup: hasDecisionRows,
        capabilities,
      }),
    [providers, grouped, providerNames, hasDecisionRows, capabilities]
  );
  // Each row shows its model's capabilities as badges.
  const capabilitiesByValue = useMemo(() => {
    const byValue = new Map<string, Capability[]>();
    const add = (list: ModelOptionProvider[] | undefined, prefix: string) => {
      for (const provider of list ?? []) {
        for (const model of provider.model_configurations) {
          if (model.id == null) continue;
          byValue.set(
            prefix + String(model.id),
            CAPABILITY_ORDER.filter((capability) =>
              hasModelCapability(model, [capability])
            )
          );
        }
      }
    };
    add(providers, "");
    add(decisionProviders, DECISION_SELECT_PREFIX);
    return byValue;
  }, [providers, decisionProviders]);
  const { shownModelRows, shownDecisionRows } = useMemo(() => {
    const describeRow = (row: SelectOption): SelectOption => {
      const rowCapabilities = capabilitiesByValue.get(row.value) ?? [];
      // The same badges as the model rows on AI Providers, as the description.
      return rowCapabilities.length > 0
        ? {
            ...row,
            description: richNodes(
              <CapabilityBadges capabilities={rowCapabilities} />
            ),
          }
        : row;
    };
    return {
      shownModelRows: mapRows(models, describeRow),
      shownDecisionRows: decisionRows.map(describeRow),
    };
  }, [models, decisionRows, capabilitiesByValue]);
  const fallbackRow =
    selectedFallback?.value === toSelectValue(value) &&
    !hasOptionValue(models, selectedFallback.value)
      ? selectedFallback
      : undefined;
  const options = useMemo((): SelectOptions => {
    const autoValue = autoOption
      ? toSelectValue(autoOption.modelConfigurationId)
      : undefined;
    // The router's own row is hidden below, so Auto keeps its search terms.
    const routerRow = autoValue
      ? models
          .flatMap((option) =>
            "options" in option ? option.options : [option]
          )
          .find((row) => row.value === autoValue)
      : undefined;
    const autoRows: SelectOption[] = autoOption
      ? [
          {
            value: toSelectValue(autoOption.modelConfigurationId),
            title: autoOption.label,
            description: autoOption.description,
            icon: SvgSparkle,
            keywords: routerRow
              ? [routerRow.title, ...(routerRow.keywords ?? [])]
              : undefined,
          },
        ]
      : [];
    const shownModels: SelectOptions = autoValue
      ? shownModelRows.flatMap((option): SelectOptions => {
          if (!("options" in option)) {
            return option.value === autoValue ? [] : [option];
          }
          const rows = option.options.filter((row) => row.value !== autoValue);
          return rows.length > 0 ? [{ ...option, options: rows }] : [];
        })
      : shownModelRows;
    if (!globalDefault && shownDecisionRows.length === 0 && !fallbackRow) {
      return autoRows.length > 0
        ? [...autoRows, ...wrapLoose(shownModels)]
        : shownModels;
    }
    // Loose model rows go under an untitled divider, so a line always
    // separates them from the rows above.
    const looseModels = shownModels.filter(
      (option): option is SelectOption => !("options" in option)
    );
    return [
      ...(globalDefault
        ? [
            {
              value: GLOBAL_DEFAULT_SELECT_VALUE,
              title: globalDefault.label ?? t("globalDefault.label"),
              description: globalDefault.description ?? undefined,
              icon: globalDefault.icon ?? getModelIcon("", ""),
            },
          ]
        : []),
      ...autoRows,
      ...(fallbackRow ? [fallbackRow] : []),
      ...(decisionTitle && shownDecisionRows.length > 0
        ? [{ title: decisionTitle, options: shownDecisionRows }]
        : []),
      ...(looseModels.length === shownModels.length
        ? [{ options: looseModels }]
        : shownModels),
    ];
  }, [
    models,
    shownModelRows,
    globalDefault,
    autoOption,
    t,
    decisionTitle,
    shownDecisionRows,
    fallbackRow,
  ]);

  // Server search only when nothing loaded matches. The query is remembered
  // so a merged page, which changes `modelPaging`, does not re-run it.
  const [query, setQuery] = useState("");
  const trimmedQuery = query.trim();
  const currentQueryRef = useRef("");
  const lastServerSearchRef = useRef("");
  useEffect(() => {
    currentQueryRef.current = trimmedQuery;
    if (trimmedQuery === "") {
      // A cleared or closed search forgets its server query, so the next
      // one runs even after a listing refresh dropped the merged matches.
      lastServerSearchRef.current = "";
      return;
    }
    // Only the paged models count: the decision section is fully loaded, so
    // its match must not hide a language model that is not loaded yet.
    if (!modelPaging?.hasMore || hasLoadedMatch(models, trimmedQuery)) return;
    if (lastServerSearchRef.current === trimmedQuery) return;
    const handle = setTimeout(() => {
      modelPaging
        .search(trimmedQuery)
        .then((searched) => {
          // A search that lands after its query was cleared is not remembered.
          if (searched && currentQueryRef.current === trimmedQuery) {
            lastServerSearchRef.current = trimmedQuery;
          }
        })
        .catch(console.error);
    }, SERVER_SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(handle);
  }, [modelPaging, trimmedQuery, models]);

  // Which provider each row belongs to, so scrolling pages the providers
  // whose rows are on show rather than one hidden behind a folded group.
  const providerIdByValue = useMemo(() => {
    const byValue = new Map<string, number>();
    for (const provider of providers) {
      for (const mc of provider.model_configurations) {
        if (mc.id != null) byValue.set(String(mc.id), provider.id);
      }
    }
    return byValue;
  }, [providers]);

  // The end of the list pages the next window: of the current server
  // search's matches while searching, of a shown truncated provider otherwise.
  const loadNextWindow = useCallback(
    (shown: SelectOption[]) => {
      if (!modelPaging || modelPaging.isLoading) return;
      if (trimmedQuery !== "") {
        if (
          lastServerSearchRef.current === trimmedQuery &&
          modelPaging.searchHasMore
        ) {
          modelPaging.loadMoreSearch().catch(console.error);
        }
        return;
      }
      if (!modelPaging.hasMore) return;
      const shownProviderIds = [
        ...new Set(
          shown.flatMap((option) => providerIdByValue.get(option.value) ?? [])
        ),
      ];
      // A caller's filter can hide every loaded model of a provider that has
      // more pages, so with no shown provider left to page, page any.
      modelPaging
        .loadMore(shownProviderIds)
        .then((loaded) => (loaded ? undefined : modelPaging.loadMore()))
        .catch(console.error);
    },
    [modelPaging, trimmedQuery, providerIdByValue]
  );

  // Disabled by its caller, or with no row to offer, the select shows the
  // placeholder rather than a value or the Global Default row. A pending
  // save keeps showing the value it saves.
  const showPlaceholder =
    disabled ||
    (models.length === 0 && decisionRows.length === 0 && !autoOption);
  const savedValue =
    decisionSection?.selected && value !== null
      ? DECISION_SELECT_PREFIX + value
      : toSelectValue(value);
  const selectValue = showPlaceholder
    ? ""
    : pick.isPending && latestPick !== null
      ? latestPick
      : savedValue;

  // The Global Default row is what null shows as; otherwise a non-nullable
  // field's own value is its floor. Either way a re-pick is a no-op.
  const defaultOption = showPlaceholder
    ? undefined
    : globalDefault
      ? GLOBAL_DEFAULT_SELECT_VALUE
      : nullable || value === null
        ? undefined
        : selectValue;

  return (
    <InputSingleSelect
      search
      value={selectValue}
      defaultOption={defaultOption}
      disabled={disabled}
      // A spinner beside the chevron while a pick saves; the field stays usable.
      loading={pick.isPending}
      isError={isError}
      onValueChange={(next) => {
        const isDecisionPick =
          !!decisionSection && next.startsWith(DECISION_SELECT_PREFIX);
        // A non-nullable field never emits null, and an empty emission (a
        // re-pick of the pending model) must not blank what it shows.
        if (!nullable && !isDecisionPick && fromSelectValue(next) === null)
          return;
        setLatestPick(next);
        if (decisionSection && next.startsWith(DECISION_SELECT_PREFIX)) {
          const decisionId = fromSelectValue(
            next.slice(DECISION_SELECT_PREFIX.length)
          );
          if (decisionId !== null) {
            pick.run(() => decisionSection.onChange(decisionId));
          }
          return;
        }
        const id = fromSelectValue(next);
        // The Global Default row stands for null, so picking it while
        // nothing is chosen changes nothing; the family cannot tell, since
        // the select's own value is empty then.
        // While a pick saves, the value is about to change, so a null pick
        // queues behind it.
        if (
          id === null &&
          value === null &&
          !emitNullWhenEmpty &&
          !pick.isPending
        )
          return;
        pick.run(() =>
          // SAFETY: a null id returned above unless the field is nullable.
          onChange(id as EmittedModelConfigurationId<Nullable>)
        );
      }}
      placeholder={placeholder ?? t("placeholder")}
      aria-label={ariaLabel}
      options={options}
      onSearchChange={modelPaging ? setQuery : undefined}
      onReachEnd={modelPaging ? loadNextWindow : undefined}
      id={id}
    />
  );
}
