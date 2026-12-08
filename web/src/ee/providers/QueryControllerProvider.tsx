"use client";

import { useCallback, useEffect, useRef, useState, useMemo } from "react";
import { useTranslations } from "next-intl";
import {
  BaseFilters,
  SearchDocWithContent,
  SearchFlowClassificationResponse,
  SearchFullResponse,
} from "@/lib/search/types";
import { classifyQuery, searchDocuments } from "@/ee/lib/search/svc";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { useIsSearchModeAvailable } from "@/lib/settings/hooks";
import { useUser } from "@/providers/UserProvider";
import {
  QueryControllerContext,
  QueryControllerValue,
  QueryState,
  AppMode,
  SubmitQueryOptions,
} from "@/providers/QueryControllerProvider";

interface QueryControllerProviderProps {
  children: React.ReactNode;
}

export function QueryControllerProvider({
  children,
}: QueryControllerProviderProps) {
  const t = useTranslations("admin.search");
  const appPosition = useAppPosition();
  const businessTier = useTierAtLeast(Tier.BUSINESS);
  const searchUiEnabled = useIsSearchModeAvailable();
  const { user } = useUser();

  // ── Merged query state (discriminated union) ──────────────────────────
  const [state, setState] = useState<QueryState>({
    phase: "idle",
    appMode: "chat",
  });

  // Persistent app-mode preference — survives phase transitions and is
  // used to restore the correct mode when resetting back to idle.
  const appModeRef = useRef<AppMode>("chat");
  // Read by reset, so its identity, and the navigation reset, stay stable.
  const searchAvailableRef = useRef(false);

  // ── App mode sync from user preferences ───────────────────────────────
  const persistedMode = user?.preferences?.default_app_mode;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- copies the saved app mode and search tier into the refs that the stable reset callback reads after commit
  useEffect(() => {
    searchAvailableRef.current = businessTier && searchUiEnabled;
    let mode: AppMode = "chat";
    if (businessTier && searchUiEnabled && persistedMode) {
      const lower = persistedMode.toLowerCase();
      mode = (["auto", "search", "chat"] as const).includes(lower as AppMode)
        ? (lower as AppMode)
        : "chat";
    }
    appModeRef.current = mode;
    setState((prev) =>
      prev.phase === "idle" ? { phase: "idle", appMode: mode } : prev
    );
  }, [businessTier, searchUiEnabled, persistedMode]);

  const setAppMode = useCallback(
    (mode: AppMode) => {
      if (!businessTier || !searchUiEnabled || state.phase !== "idle") return;
      appModeRef.current = mode;
      // Re-check inside the updater: a phase transition queued in the same
      // batch must not be rolled back to idle.
      setState((prev) =>
        prev.phase === "idle" ? { phase: "idle", appMode: mode } : prev
      );
    },
    [businessTier, searchUiEnabled, state.phase]
  );

  // ── Ancillary state ───────────────────────────────────────────────────
  const [query, setQuery] = useState<string | null>(null);
  const [searchResults, setSearchResults] = useState<SearchDocWithContent[]>(
    []
  );
  const [llmSelectedDocIds, setLlmSelectedDocIds] = useState<string[] | null>(
    null
  );
  const [error, setError] = useState<string | null>(null);

  // Abort controllers for in-flight requests
  const classifyAbortRef = useRef<AbortController | null>(null);
  const searchAbortRef = useRef<AbortController | null>(null);

  const abortPendingRequests = useCallback(() => {
    classifyAbortRef.current?.abort();
    classifyAbortRef.current = null;
    searchAbortRef.current?.abort();
    searchAbortRef.current = null;
  }, []);

  /**
   * Perform document search (pure data-fetching, no phase side effects)
   */
  const performSearch = useCallback(
    async (searchQuery: string, filters?: BaseFilters): Promise<void> => {
      if (searchAbortRef.current) {
        searchAbortRef.current.abort();
      }

      const controller = new AbortController();
      searchAbortRef.current = controller;

      try {
        const response: SearchFullResponse = await searchDocuments(
          searchQuery,
          {
            filters,
            numHits: 30,
            includeContent: false,
            signal: controller.signal,
          }
        );

        if (response.error) {
          setError(response.error);
          setSearchResults([]);
          setLlmSelectedDocIds(null);
          return;
        }

        setError(null);
        setSearchResults(response.search_docs);
        setLlmSelectedDocIds(response.llm_selected_doc_ids ?? null);
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") {
          throw err;
        }

        setError(t("errors.searchFailed.message"));
        setSearchResults([]);
        setLlmSelectedDocIds(null);
      }
    },
    [t]
  );

  /**
   * Classify a query as search or chat
   */
  const performClassification = useCallback(
    async (classifyQueryText: string): Promise<"search" | "chat"> => {
      if (classifyAbortRef.current) {
        classifyAbortRef.current.abort();
      }

      const controller = new AbortController();
      classifyAbortRef.current = controller;

      try {
        const response: SearchFlowClassificationResponse = await classifyQuery(
          classifyQueryText,
          controller.signal
        );

        const result = response.is_search_flow ? "search" : "chat";
        return result;
      } catch (error) {
        if (error instanceof Error && error.name === "AbortError") {
          throw error;
        }

        setError(t("errors.classificationFailed.message"));
        return "chat";
      }
    },
    [t]
  );

  /**
   * Submit a query - routes based on app mode
   */
  const submit = useCallback(
    async (
      submitQuery: string,
      onChat: (query: string) => void,
      { filters, chatOnly = false }: SubmitQueryOptions = {}
    ): Promise<void> => {
      // A search or classification from an earlier submit must not write
      // its results or phase after this query.
      abortPendingRequests();
      setQuery(submitQuery);
      setError(null);

      const currentAppMode = appModeRef.current;

      const routeToChat = () => {
        setState({ phase: "chat" });
        setSearchResults([]);
        setLlmSelectedDocIds(null);
        onChat(submitQuery);
      };

      // Always route through chat if:
      // 1. Not Enterprise Enabled
      // 2. Admin has disabled the Search UI
      // 3. Not in the "New Session" tab
      // 4. In "New Session" tab but app-mode is "Chat"
      // 5. The caller needs chat
      if (
        chatOnly ||
        !businessTier ||
        !searchUiEnabled ||
        !appPosition.isNewSession() ||
        currentAppMode === "chat"
      ) {
        routeToChat();
        return;
      }

      // Search mode: immediately show SearchUI with loading state
      if (currentAppMode === "search") {
        setState({ phase: "searching" });
        try {
          await performSearch(submitQuery, filters);
        } catch (err) {
          if (err instanceof Error && err.name === "AbortError") return;
          throw err;
        }
        setState({ phase: "search-results" });
        return;
      }

      // Auto mode: classify first, then route
      setState({ phase: "classifying" });
      try {
        const result = await performClassification(submitQuery);

        if (result === "search") {
          setState({ phase: "searching" });
          await performSearch(submitQuery, filters);
          setState({ phase: "search-results" });
          appModeRef.current = "search";
        } else {
          routeToChat();
        }
      } catch (error) {
        if (error instanceof Error && error.name === "AbortError") {
          return;
        }

        routeToChat();
      }
    },
    [
      abortPendingRequests,
      appPosition,
      performClassification,
      performSearch,
      businessTier,
      searchUiEnabled,
    ]
  );

  /**
   * Re-run the current search query with updated server-side filters
   */
  const refineSearch = useCallback(
    async (filters: BaseFilters): Promise<void> => {
      if (!query) return;
      setState({ phase: "searching" });
      try {
        await performSearch(query, filters);
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") return;
        throw err;
      }
      setState({ phase: "search-results" });
    },
    [query, performSearch]
  );

  /**
   * Reset all state to initial values
   */
  const reset = useCallback(
    (appMode?: AppMode) => {
      abortPendingRequests();
      // Unlike setAppMode, this applies outside idle too, e.g. from search
      // results.
      if (appMode && searchAvailableRef.current) {
        appModeRef.current = appMode;
      }
      setQuery(null);
      setState({ phase: "idle", appMode: appModeRef.current });
      setSearchResults([]);
      setLlmSelectedDocIds(null);
      setError(null);
    },
    [abortPendingRequests]
  );

  const value: QueryControllerValue = useMemo(
    () => ({
      state,
      setAppMode,
      searchResults,
      llmSelectedDocIds,
      error,
      submit,
      refineSearch,
      reset,
    }),
    [
      state,
      setAppMode,
      searchResults,
      llmSelectedDocIds,
      error,
      submit,
      refineSearch,
      reset,
    ]
  );

  // Sync state with navigation context
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- resets the query controller when the router's app position changes
  useEffect(reset, [appPosition, reset]);

  return (
    <QueryControllerContext.Provider value={value}>
      {children}
    </QueryControllerContext.Provider>
  );
}
