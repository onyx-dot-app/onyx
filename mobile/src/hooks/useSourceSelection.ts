import { useCallback, useMemo, useState } from "react";

import {
  applySourcePreferences,
  mergeSourcePreferences,
  parseSourcePreferences,
  type DocumentSource,
  type SourcePreferencesSnapshot,
} from "@/chat/sources";
import { appStorage } from "@/state/storage";
import { useSession } from "@/state/session";

function storageKey(serverUrl: string): string {
  return `onyx.chat.source_preferences.${serverUrl}`;
}

function readSnapshot(
  serverUrl: string | null,
): SourcePreferencesSnapshot | null {
  if (serverUrl === null) return null;
  try {
    return parseSourcePreferences(appStorage.getString(storageKey(serverUrl)));
  } catch (error) {
    console.warn("Reading saved source preferences failed", error);
    return null;
  }
}

function writeSnapshot(
  serverUrl: string | null,
  snapshot: SourcePreferencesSnapshot,
): void {
  if (serverUrl === null) return;
  try {
    appStorage.set(storageKey(serverUrl), JSON.stringify(snapshot));
  } catch (error) {
    console.warn("Saving source preferences failed", error);
  }
}

const NO_SOURCES: DocumentSource[] = [];

export interface SourceSelection {
  selectedSources: DocumentSource[];
  initialized: boolean;
  isSourceEnabled: (source: DocumentSource) => boolean;
  toggleSource: (source: DocumentSource) => void;
  setSources: (sources: DocumentSource[]) => void;
  enableAllSources: () => void;
  disableAllSources: () => void;
}

export function useSourceSelection(
  availableSources: DocumentSource[],
): SourceSelection {
  const serverUrl = useSession((state) => state.serverUrl);

  const availableKey = availableSources.join(",");
  const [state, setState] = useState<{
    key: string;
    selected: DocumentSource[];
  }>({ key: "", selected: NO_SOURCES });

  const initialized = availableSources.length > 0 && state.key === availableKey;

  if (availableSources.length > 0 && state.key !== availableKey) {
    setState({
      key: availableKey,
      selected: mergeSourcePreferences(
        availableSources,
        readSnapshot(serverUrl),
      ),
    });
  }

  const selectedSources = initialized ? state.selected : NO_SOURCES;

  const commit = useCallback(
    (next: DocumentSource[]) => {
      setState({ key: availableKey, selected: next });
      writeSnapshot(
        serverUrl,
        applySourcePreferences(next, availableSources, readSnapshot(serverUrl)),
      );
    },
    [availableKey, availableSources, serverUrl],
  );

  const selectedSet = useMemo(
    () => new Set(selectedSources),
    [selectedSources],
  );

  const isSourceEnabled = useCallback(
    (source: DocumentSource) => selectedSet.has(source),
    [selectedSet],
  );

  const toggleSource = useCallback(
    (source: DocumentSource) => {
      if (!availableSources.includes(source)) return;
      commit(
        selectedSet.has(source)
          ? selectedSources.filter((candidate) => candidate !== source)
          : [...selectedSources, source],
      );
    },
    [availableSources, commit, selectedSet, selectedSources],
  );

  const setSources = useCallback(
    (sources: DocumentSource[]) => commit([...sources]),
    [commit],
  );

  const enableAllSources = useCallback(
    () => commit([...availableSources]),
    [availableSources, commit],
  );

  const disableAllSources = useCallback(() => commit(NO_SOURCES), [commit]);

  return {
    selectedSources,
    initialized,
    isSourceEnabled,
    toggleSource,
    setSources,
    enableAllSources,
    disableAllSources,
  };
}
