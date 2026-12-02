"use client";

import { SWRConfig } from "swr";
import { useUser } from "@/providers/UserProvider";
import {
  createOutputThumbnailCache,
  type OutputThumbnailCache,
  readOutputThumbnailCache,
  retainOutputThumbnailCache,
} from "@/app/craft/services/outputThumbnailCache";
import { useTranslations } from "next-intl";
import { useEffect, useLayoutEffect, useState } from "react";
import { Button, Dropdown, Tag, Text } from "@opal/components";
import { CardGrid, toast } from "@opal/layouts";
import { SvgLoader, SvgChevronDown, SvgChevronRight } from "@opal/icons";
import { useBuildSessionStore } from "@/app/craft/hooks/useBuildSessionStore";
import { isAuthStatusError, isNotFoundError } from "@/lib/fetcher";
import {
  readOutputInventorySnapshot,
  saveOutputInventorySnapshot,
  clearOutputInventorySnapshot,
} from "@/app/craft/services/outputInventorySnapshots";
import { WorkspaceHome } from "@/sections/output-panel/WorkspaceHome";
import {
  OutputTile,
  OutputFolderTile,
  OutputAppTile,
  OutputUnavailableTile,
} from "@/app/craft/components/output-panel/OutputTile";
import type { OutputCard, OutputFile } from "@/app/craft/types/streamingTypes";

interface OutputsTabProps {
  sessionId: string | null;
  isActive: boolean;
  searchQuery?: string;
  onFileOpen: (path: string, fileName: string) => void;
  outputCards?: readonly OutputCard[];
  onMarkAllViewed?: (cards: readonly OutputCard[]) => Promise<void>;
  turnIndex?: number | null;
  onTurnChange?: (turnIndex: number | null) => void;
  onAppOpen?: (output: OutputCard) => void;
}

export default function OutputsTab(props: OutputsTabProps) {
  const { user } = useUser();
  return (
    <OutputsScope key={user?.id ?? "anonymous"} {...props} userId={user?.id} />
  );
}

function OutputsScope(props: OutputsTabProps & { userId: string | undefined }) {
  const [{ cache, provider }] = useState(() => {
    const cache =
      readOutputThumbnailCache(props.userId) ??
      createOutputThumbnailCache(128, 16 * 1024 * 1024, props.userId);
    return { cache, provider: cache.createProvider() };
  });
  useLayoutEffect(() => {
    retainOutputThumbnailCache(props.userId, cache);
  }, [cache, props.userId]);
  return (
    <SWRConfig value={{ provider: () => provider }}>
      <OutputsBrowser key={props.sessionId} {...props} cache={cache} />
    </SWRConfig>
  );
}

type ListedOutput =
  | { path: string; kind: "unavailable"; card: OutputCard }
  | { path: string; kind: "file"; file: OutputFile; card?: OutputCard };

function listOutputFiles(
  inventory: Record<string, OutputFile> | null,
  liveInventory: Record<string, OutputFile> | null,
  hasCompleteInventory: boolean,
  cards: readonly OutputCard[],
  turnIndex: number | null
): ListedOutput[] {
  const fileCards = new Map(
    cards
      .filter((card) => card.kind === "file")
      .map((card) => [card.path, card])
  );
  const paths = new Set([...Object.keys(inventory ?? {}), ...fileCards.keys()]);
  const files: ListedOutput[] = [];
  for (const path of paths) {
    const card = fileCards.get(path);
    if (turnIndex !== null && card?.turn_index !== turnIndex) continue;
    if (
      card &&
      !liveInventory?.[path] &&
      (card.deleted || hasCompleteInventory)
    ) {
      // A missing output still belongs in the turn that produced it.
      if (turnIndex !== null) files.push({ path, kind: "unavailable", card });
      continue;
    }
    const file = inventory?.[path];
    if (file) {
      files.push({ path, kind: "file", file, card });
    } else if (card) {
      files.push({
        path,
        kind: "file",
        card,
        file: {
          path,
          size: card.size_bytes ?? 0,
          revision: `card:${card.revision}`,
        },
      });
    }
  }
  return files.sort((first, second) => first.path.localeCompare(second.path));
}

function OutputsBrowser({
  sessionId,
  isActive,
  onFileOpen,
  searchQuery = "",
  userId,
  cache,
  outputCards,
  onMarkAllViewed,
  turnIndex = null,
  onTurnChange,
  onAppOpen,
}: OutputsTabProps & {
  userId: string | undefined;
  cache: OutputThumbnailCache;
}) {
  const t = useTranslations("craft.outputsTab");
  const turnT = useTranslations("craft.turnOutputs");
  const [markingViewed, setMarkingViewed] = useState(false);
  const filters = useBuildSessionStore((state) =>
    sessionId ? state.sessions.get(sessionId)?.outputsTabState : undefined
  );
  const [standaloneFilters, setStandaloneFilters] = useState({
    folder: "",
    fileType: "all",
  });
  const { folder, fileType } = filters ?? standaloneFilters;
  const setFolder = (folder: string) => {
    if (sessionId && filters)
      useBuildSessionStore
        .getState()
        .updateOutputsTabState(sessionId, { folder });
    else setStandaloneFilters((current) => ({ ...current, folder }));
  };
  const setFileType = (fileType: string) => {
    if (sessionId && filters)
      useBuildSessionStore
        .getState()
        .updateOutputsTabState(sessionId, { fileType });
    else setStandaloneFilters((current) => ({ ...current, fileType }));
  };
  const [snapshot, setSnapshot] = useState(() =>
    userId && sessionId
      ? readOutputInventorySnapshot(userId, sessionId)
      : undefined
  );
  const liveInventory = useBuildSessionStore((state) =>
    sessionId ? (state.sessions.get(sessionId)?.outputInventory ?? null) : null
  );
  const status = useBuildSessionStore((state) =>
    sessionId ? state.sessions.get(sessionId)?.outputInventoryStatus : undefined
  );
  const error = useBuildSessionStore((state) =>
    sessionId ? state.sessions.get(sessionId)?.outputInventoryError : undefined
  );
  const terminal = isAuthStatusError(error) || isNotFoundError(error);
  if (snapshot !== undefined && (liveInventory !== null || terminal))
    setSnapshot(undefined);
  const inventory = terminal ? null : (liveInventory ?? snapshot ?? null);
  useLayoutEffect(() => {
    cache.activateSession(sessionId);
    if (sessionId) {
      if (terminal) cache.clearSession(sessionId);
      else if (liveInventory !== null)
        cache.reconcileSession(sessionId, liveInventory, status === "complete");
    }
    return () => cache.activateSession(null);
  }, [cache, sessionId, liveInventory, status, terminal]);
  useEffect(() => {
    if (!userId || !sessionId) return;
    if (terminal) clearOutputInventorySnapshot(userId, sessionId);
    else if (liveInventory !== null && status === "complete")
      saveOutputInventorySnapshot(userId, sessionId, liveInventory);
  }, [userId, sessionId, liveInventory, status, terminal]);
  const cards = terminal ? [] : (outputCards ?? []);
  const files = listOutputFiles(
    inventory,
    liveInventory,
    liveInventory !== null && status === "complete",
    cards,
    turnIndex
  );
  const query = searchQuery.trim().toLocaleLowerCase();
  const filtered = Boolean(query) || fileType !== "all" || turnIndex !== null;
  const prefix = folder ? `outputs/${folder}/` : "outputs/";
  const scoped = files.filter((file) => file.path.startsWith(prefix));
  const extensionOptions = [
    ...new Set(scoped.map((file) => getOutputExtension(file.path))),
  ].sort();
  const filterLabel = (value: string) =>
    value === "all" || value === "folders"
      ? t(`filter.${value}`)
      : value === "extension:"
        ? t("filter.noExtension")
        : `.${value.slice("extension:".length)}`;
  const filterOptions = [
    "all",
    "folders",
    ...extensionOptions.map((extension) => `extension:${extension}`),
  ];
  const visibleFiles = scoped.filter((file) => {
    if (fileType === "folders") return false;
    const relative = file.path.slice(prefix.length);
    return filtered
      ? file.path.toLocaleLowerCase().includes(query) &&
          (fileType === "all" ||
            `extension:${getOutputExtension(file.path)}` === fileType)
      : !relative.includes("/");
  });
  const folders =
    fileType === "folders" || !filtered
      ? [
          ...new Set(
            scoped.flatMap((file) => {
              const relative = file.path.slice(prefix.length);
              return relative.includes("/")
                ? [relative.split("/")[0] ?? ""]
                : [];
            })
          ),
        ]
          .filter((name) => name.toLocaleLowerCase().includes(query))
          .sort()
      : [];
  const segments = folder ? folder.split("/") : [];
  const apps = cards.filter(
    (card) =>
      card.kind === "app" &&
      (!card.deleted || turnIndex !== null) &&
      !folder &&
      fileType === "all" &&
      (turnIndex === null || card.turn_index === turnIndex) &&
      (card.name.toLocaleLowerCase().includes(query) ||
        turnT("appTitle").toLocaleLowerCase().includes(query))
  );

  const visiblePaths = new Set(visibleFiles.map((file) => file.path));
  for (const file of scoped) {
    if (folders.some((name) => file.path.startsWith(`${prefix}${name}/`)))
      visiblePaths.add(file.path);
  }
  const unreadInView = cards.filter(
    (card) =>
      !card.deleted &&
      (card.viewed_revision ?? 0) < card.revision &&
      (card.kind === "app" ? apps.includes(card) : visiblePaths.has(card.path))
  );

  return (
    <WorkspaceHome title={t("home.description")} wide>
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2">
        <nav
          aria-label={t("folders.ariaLabel")}
          className="flex min-w-0 flex-wrap items-center gap-0.5"
        >
          <Button
            prominence="tertiary"
            size="xs"
            onClick={() => setFolder("")}
            aria-current={!folder ? "page" : undefined}
          >
            {t("folders.root")}
          </Button>
          {segments.map((segment, index) => (
            <div
              key={segments.slice(0, index + 1).join("/")}
              className="flex items-center gap-0.5"
            >
              <SvgChevronRight
                size={12}
                className="stroke-text-03 shrink-0"
                aria-hidden
              />
              <Button
                prominence="tertiary"
                size="xs"
                onClick={() =>
                  setFolder(segments.slice(0, index + 1).join("/"))
                }
                aria-current={
                  index === segments.length - 1 ? "page" : undefined
                }
              >
                {segment}
              </Button>
            </div>
          ))}
        </nav>
        <div className="flex items-center gap-1">
          {onMarkAllViewed && (
            <Button
              prominence="tertiary"
              size="xs"
              disabled={markingViewed || unreadInView.length === 0}
              aria-busy={markingViewed}
              onClick={async () => {
                if (markingViewed) return;
                setMarkingViewed(true);
                try {
                  await onMarkAllViewed(unreadInView);
                } catch {
                  toast.error(t("markAllViewed.error"));
                } finally {
                  setMarkingViewed(false);
                }
              }}
            >
              {t("markAllViewed.label")}
            </Button>
          )}
          <Dropdown align="end">
            <Dropdown.Trigger asChild>
              <Button
                prominence="tertiary"
                size="xs"
                rightIcon={SvgChevronDown}
                aria-label={t("filter.label")}
              >
                {filterLabel(fileType)}
              </Button>
            </Dropdown.Trigger>
            <Dropdown.Data
              label={t("filter.label")}
              value={fileType}
              items={filterOptions.map((type) => ({
                kind: "option",
                value: type,
                title: filterLabel(type),
              }))}
              onSelect={(option) => {
                setFileType(option.value);
              }}
            />
          </Dropdown>
        </div>
      </div>
      {turnIndex !== null && (
        <div className="flex items-center ps-0.5 pb-3">
          <Tag
            title={t("scope.turn", { turn: turnIndex + 1 })}
            onRemove={onTurnChange ? () => onTurnChange(null) : undefined}
          />
        </div>
      )}
      {visibleFiles.length === 0 &&
      folders.length === 0 &&
      apps.length === 0 ? (
        <div
          className="flex items-center justify-center gap-2 text-center"
          role="status"
        >
          {inventory === null && isActive && status !== "error" && (
            <SvgLoader
              size={20}
              className="motion-safe:animate-spin"
              aria-hidden
            />
          )}
          <Text font="main-ui-muted" color="text-03">
            {t(
              turnIndex !== null || (filtered && files.length > 0)
                ? "filtered.empty"
                : status === "error"
                  ? "error.description"
                  : status === "partial"
                    ? "incomplete.description"
                    : inventory !== null
                      ? "empty.description"
                      : isActive
                        ? "loading.label"
                        : "unavailable.description"
            )}
          </Text>
        </div>
      ) : (
        <div className="flex w-full flex-col gap-3">
          {folders.length > 0 && (
            <CardGrid columns="two-to-three">
              {folders.map((name) => (
                <OutputFolderTile
                  key={name}
                  name={name}
                  isUnseen={cards.some(
                    (card) =>
                      !card.deleted &&
                      (turnIndex === null || card.turn_index === turnIndex) &&
                      (card.viewed_revision ?? 0) < card.revision &&
                      card.path.startsWith(`${prefix}${name}/`)
                  )}
                  onOpen={() => setFolder(folder ? `${folder}/${name}` : name)}
                />
              ))}
            </CardGrid>
          )}
          {sessionId && (visibleFiles.length > 0 || apps.length > 0) && (
            <CardGrid columns="two-to-three">
              {apps.map((app) =>
                app.deleted ? (
                  <OutputUnavailableTile key={app.id} card={app} />
                ) : (
                  <OutputAppTile
                    key={app.id}
                    name={turnT("appTitle")}
                    isUnseen={(app.viewed_revision ?? 0) < app.revision}
                    onOpen={() => onAppOpen?.(app)}
                  />
                )
              )}
              {visibleFiles.map((output) =>
                output.kind === "unavailable" ? (
                  <OutputUnavailableTile
                    key={output.path}
                    card={output.card}
                    showPath={filtered}
                  />
                ) : (
                  <OutputTile
                    key={output.path}
                    sessionId={sessionId}
                    file={output.file}
                    showPath={filtered}
                    isActive={isActive && !!liveInventory?.[output.path]}
                    isUnseen={
                      !!output.card &&
                      !output.card.deleted &&
                      (output.card.viewed_revision ?? 0) < output.card.revision
                    }
                    onFileOpen={onFileOpen}
                  />
                )
              )}
            </CardGrid>
          )}
        </div>
      )}
      {files.length > 0 && (status === "error" || status === "partial") && (
        <div role="status" className="pt-2 text-center">
          <Text font="secondary-body" color="text-03">
            {t(
              status === "error"
                ? "error.description"
                : "incomplete.description"
            )}
          </Text>
        </div>
      )}
    </WorkspaceHome>
  );
}

function getOutputExtension(path: string): string {
  return /\.([^./]+)$/.exec(path)?.[1]?.toLowerCase() ?? "";
}
