"use client";

import type { Route } from "next";
import {
  listSourceMetadata,
  sourceMatchesSearch,
} from "@/lib/connectors/utils";
import {
  SourceCategory,
  SourceMetadata,
  federatedSourceToRegularSource,
} from "@/lib/connectors/types/source";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useTranslations } from "next-intl";
import { Content, SettingsLayouts, Section } from "@opal/layouts";
import { useDeferredValue, useEffect, useRef, useState } from "react";
import { InputTypeIn, Text } from "@opal/components";
import { useGridNavigation, useHotkey } from "@opal/hooks";
import { useFederatedConnectors } from "@/lib/connectors/hooks";
import { FederatedConnectorDetail } from "@/lib/types";
import { useSettings } from "@/lib/settings/hooks";
import { capReached } from "@/lib/playground/caps";
import { usePlaygroundCaps } from "@/lib/playground/hooks";
import PlaygroundCapsNotice from "@/lib/playground/PlaygroundCapsNotice";
import { ConnectorSourceCard } from "@/lib/connectors/components";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import {
  useConnectorReturn,
  withConnectorReturn,
} from "@/lib/connectors/returnTo";
import {
  CATALOG_CATEGORIES,
  SOURCE_CATEGORY_LABEL_KEYS,
  SOURCE_DESCRIPTION_KEYS,
} from "@/lib/connectors/constants";

const route = ADMIN_ROUTES.CONNECTORS;

// Four columns at the full settings width, three and then two as the
// `sourcecards` container narrows.
const SOURCE_CARD_GRID =
  "grid grid-cols-2 @xl/sourcecards:grid-cols-3 @3xl/sourcecards:grid-cols-4 gap-2";

/**
 * One source in the catalog. A source with a federated connector already
 * set up links to that connector instead of a fresh setup.
 */
function SourceTile({
  sourceMetadata,
  federatedConnectors,
  disabled,
  disabledReason,
  returnTo,
}: {
  sourceMetadata: SourceMetadata;
  federatedConnectors?: FederatedConnectorDetail[];
  disabled?: boolean;
  disabledReason?: string;
  returnTo: Route | null;
}) {
  const t = useTranslations("admin.addConnector");
  const description = t(SOURCE_DESCRIPTION_KEYS[sourceMetadata.internalName]);

  const existingFederatedConnector =
    sourceMetadata.federated && federatedConnectors
      ? federatedConnectors.find(
          (connector) =>
            federatedSourceToRegularSource(connector.source) ===
            sourceMetadata.internalName
        )
      : null;

  // A page to go back to, such as the playground's onboarding, rides along to
  // the add page, which goes back there once the connector is added.
  const navigationUrl = existingFederatedConnector
    ? (`/admin/federated/${existingFederatedConnector.id}` as Route)
    : (withConnectorReturn(sourceMetadata.adminUrl, returnTo) ??
      (sourceMetadata.adminUrl as Route));

  return (
    <ConnectorSourceCard
      sourceMetadata={sourceMetadata}
      description={description}
      navigationUrl={navigationUrl}
      // A federated connection adds no pair, and a source that offers one
      // links to its setup from its own form, which refuses an indexed
      // connector at the cap. So such a source stays open.
      disabled={disabled && !sourceMetadata.federated}
      disabledReason={disabledReason}
    />
  );
}

export default function ConnectorsPage() {
  const t = useTranslations("admin.addConnector");
  const adminRouteTitle = useAdminRouteTitle();
  const sources = listSourceMetadata();

  const [rawSearchTerm, setSearchTerm] = useState("");
  const searchTerm = useDeferredValue(rawSearchTerm);

  const { data: federatedConnectors } = useFederatedConnectors();
  const settings = useSettings();
  const { caps, isLoading: capsLoading } = usePlaygroundCaps();
  const returnTo = useConnectorReturn();
  const capsT = useTranslations("common.playground.caps");
  // At the playground's cap, the cards lead nowhere; the notice says why.
  const connectorCapReached = capReached(caps.connectors);
  const { appName } = settings;

  const searchInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (searchInputRef.current) {
      searchInputRef.current.focus();
    }
  }, []);

  function filterSources(sources: SourceMetadata[]) {
    if (!searchTerm) return sources;
    return sources.filter((source) => sourceMatchesSearch(source, searchTerm));
  }

  const filteredSources = filterSources(sources);
  const popularSources = sources.filter(
    (source) =>
      source.isPopular &&
      (filteredSources.includes(source) ||
        source.displayName.toLowerCase().includes(searchTerm.toLowerCase()))
  );

  function categorizeSources() {
    const categories = CATALOG_CATEGORIES.reduce(
      (acc, category) => {
        acc[category] = sources.filter(
          (source) =>
            source.category === category &&
            (filteredSources.includes(source) ||
              category.toLowerCase().includes(searchTerm.toLowerCase()))
        );
        return acc;
      },
      {} as Record<SourceCategory, SourceMetadata[]>
    );
    // The extra-connectors setting hides the AI & Observability section.
    if (settings.show_extra_connectors === false) {
      const filteredCategories = Object.entries(categories).filter(
        ([category]) => category !== SourceCategory.AiObservability
      );
      return Object.fromEntries(filteredCategories) as Record<
        SourceCategory,
        SourceMetadata[]
      >;
    }
    return categories;
  }
  const categorizedSources = categorizeSources();

  // When searching, dedupe Popular against whatever is already in results
  const resultIds = searchTerm
    ? new Set(
        Object.values(categorizedSources)
          .flat()
          .map((s) => s.internalName)
      )
    : new Set<string>();

  const dedupedPopular = searchTerm
    ? popularSources.filter((s) => !resultIds.has(s.internalName))
    : popularSources;

  /**
   * Moves focus to the search field, with the caret at the end. A term
   * passed in replaces the current one.
   */
  function focusSearch(nextTerm?: string) {
    const input = searchInputRef.current;
    if (!input) return;
    if (nextTerm !== undefined) setSearchTerm(nextTerm);
    input.focus();
    // After React writes the new value.
    requestAnimationFrame(() => {
      const end = input.value.length;
      input.setSelectionRange(end, end);
    });
  }

  useHotkey("/", () => focusSearch());

  // Arrows move between cards; leaving the top row, Escape, or typing
  // returns to search. "/" is left to the hotkey above.
  const { ref: catalogRef, focusFirst } = useGridNavigation({
    itemSelector: "[data-source-card]",
    onExit: (direction) => {
      if (direction === "up") focusSearch();
    },
    onEscape: () => focusSearch(),
    onTypeAhead: (character) => {
      if (character === "/") return false;
      focusSearch(rawSearchTerm + character);
    },
  });

  // Enter or ArrowDown moves to the first card. Escape clears the term,
  // then, on an empty field, leaves it.
  function handleSearchKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    // Keys that build or cancel an IME composition belong to the IME.
    if (e.nativeEvent.isComposing) return;
    if (e.key === "Escape") {
      e.preventDefault();
      if (rawSearchTerm !== "") setSearchTerm("");
      else e.currentTarget.blur();
      return;
    }
    if ((e.key === "Enter" || e.key === "ArrowDown") && focusFirst()) {
      e.preventDefault();
    }
  }

  return (
    <SettingsLayouts.Root width="lg" loading={capsLoading}>
      <SettingsLayouts.Header icon={route.icon} title={adminRouteTitle(route)}>
        <InputTypeIn
          icon="search"
          placeholder={t("search.placeholder")}
          ref={searchInputRef}
          value={rawSearchTerm} // keep the input bound to immediate state
          onChange={(event) => setSearchTerm(event.target.value)}
          onKeyDown={handleSearchKeyDown}
        />
        <PlaygroundCapsNotice caps={caps} />
      </SettingsLayouts.Header>
      <SettingsLayouts.Body>
        <div
          ref={catalogRef}
          className="@container/sourcecards flex flex-col gap-8"
        >
          <Section
            gap={3}
            height="fit"
            alignItems="stretch"
            justifyContent="start"
          >
            <Content
              font="main-content-emphasis"
              title={t("popular.title")}
              description={t("popular.description", { appName })}
            />
            <Section
              gap={8}
              height="fit"
              alignItems="stretch"
              justifyContent="start"
            >
              {dedupedPopular.length > 0 && (
                <Section
                  gap={3}
                  height="fit"
                  alignItems="stretch"
                  justifyContent="start"
                >
                  <div className={SOURCE_CARD_GRID}>
                    {dedupedPopular.map((source) => (
                      <SourceTile
                        key={source.internalName}
                        sourceMetadata={source}
                        federatedConnectors={federatedConnectors}
                        disabled={connectorCapReached}
                        disabledReason={capsT("connectorsTooltip")}
                        returnTo={returnTo}
                      />
                    ))}
                  </div>
                </Section>
              )}

              {Object.entries(categorizedSources)
                .filter(([_, sources]) => sources.length > 0)
                .map(([category, sources]) => (
                  <Section
                    key={category}
                    gap={3}
                    height="fit"
                    alignItems="stretch"
                    justifyContent="start"
                  >
                    <Text font="main-ui-action" color="text-03">
                      {t(
                        SOURCE_CATEGORY_LABEL_KEYS[category as SourceCategory]
                      )}
                    </Text>
                    <div className={SOURCE_CARD_GRID}>
                      {sources.map((source) => (
                        <SourceTile
                          key={source.internalName}
                          sourceMetadata={source}
                          federatedConnectors={federatedConnectors}
                          disabled={connectorCapReached}
                          disabledReason={capsT("connectorsTooltip")}
                          returnTo={returnTo}
                        />
                      ))}
                    </div>
                  </Section>
                ))}
            </Section>
          </Section>
        </div>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
