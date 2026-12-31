"use client";

/** How the Library names people, places and times on screen. */
import { useCallback } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { useNavigation } from "@opal/navigation";
import { libraryPersonLabel } from "@/lib/library/constants";
import { LIBRARY_MY_FILES_PATH, libraryFolderHref } from "@/lib/library/paths";
import type {
  LibraryChild,
  LibraryCrumb,
  LibraryOwner,
  LibraryVersionView,
} from "@/lib/library/types";
import { useUser } from "@/providers/UserProvider";

/** A crumb as a breadcrumb shows it. */
export interface LibraryCrumbLabel {
  id: string;
  label: string;
}

/**
 * Crumb labels and folder links: the viewer's own root shows the translated
 * "My files" and opens My files.
 */
export function useLibraryCrumbs(myRootId: string | null) {
  const tSidebar = useTranslations("library.sidebar");
  const tDetails = useTranslations("library.file.details");
  const navigation = useNavigation();
  const labelOf = useCallback(
    (id: string, name: string): string =>
      id === myRootId ? tSidebar("myFiles") : name,
    [myRootId, tSidebar]
  );
  const openFolder = useCallback(
    (id: string): void =>
      navigation.go(
        id === myRootId ? LIBRARY_MY_FILES_PATH : libraryFolderHref(id)
      ),
    [myRootId, navigation]
  );
  const crumbsOf = useCallback(
    (path: LibraryCrumb[]): LibraryCrumbLabel[] =>
      path.map((crumb) => ({
        id: crumb.id,
        label: labelOf(crumb.id, crumb.name),
      })),
    [labelOf]
  );
  /** The folders of a path as one line: "My files / Plans". */
  const locationOf = useCallback(
    (path: LibraryCrumb[]): string =>
      crumbsOf(path)
        .map((crumb) => crumb.label)
        .join(tDetails("locationSeparator")),
    [crumbsOf, tDetails]
  );
  /** Opens a crumb's folder; the last crumb is the open page. */
  const navigateCrumbs = (crumbs: LibraryCrumbLabel[]) => (index: number) => {
    const crumb = crumbs[index];
    if (crumb && index < crumbs.length - 1) openFolder(crumb.id);
  };
  return { labelOf, openFolder, crumbsOf, locationOf, navigateCrumbs };
}

/** How a list row and a Suggested card name where a file is and who changed
 * it. */
export function useLibraryRowLabels(rootId: string | null) {
  const t = useTranslations("library.home");
  const tTable = useTranslations("library.table");
  const tSidebar = useTranslations("library.sidebar");
  const modifiedLabel = useLibraryModifiedLabel();
  /** The folder that holds the row, or null at the top of My files. */
  const folderOf = useCallback(
    (row: LibraryChild): string | null => {
      const parent = row.location?.at(-1);
      return !parent || parent.id === rootId ? null : parent.name;
    },
    [rootId]
  );
  const makerOf = useLibraryVersionMaker();
  const subtitleOf = useCallback(
    (row: LibraryChild): string => {
      const place = folderOf(row) ?? tSidebar("myFiles");
      if (row.newest_version === 1) return t("newIn", { place });
      const maker = makerOf(newestMaker(row));
      if (maker.kind === "unknown") return t("updatedIn", { place });
      if (maker.kind === "onyx")
        return t("updatedByIn", { author: t("onyx"), place });
      if (maker.person.who === "you") return t("updatedByYouIn", { place });
      return t("updatedByIn", { author: maker.person.label, place });
    },
    [folderOf, t, tSidebar, makerOf]
  );
  /** "Today 10:34 AM by Onyx"; only the time when no one is known. */
  const modifiedOf = useCallback(
    (row: LibraryChild): string => {
      const modified = modifiedLabel(row.updated_at);
      const maker = makerOf(newestMaker(row));
      if (maker.kind === "unknown") return modified;
      const by =
        maker.kind === "onyx"
          ? { label: t("onyx"), who: "other" as const }
          : maker.person;
      return tTable("modifiedBy", { modified, who: by.who, author: by.label });
    },
    [modifiedLabel, makerOf, t, tTable]
  );
  return { folderOf, subtitleOf, modifiedOf };
}

/**
 * A person as a message names them. Messages word "you" with
 * `{who, select, you {...} other {...}}`, as each language needs.
 */
export interface LibraryPersonName {
  label: string;
  who: "you" | "other";
}

export function useLibraryPersonName(): (
  person: LibraryOwner
) => LibraryPersonName {
  const { user } = useUser();
  const viewerId = user?.id ?? null;
  return useCallback(
    (person: LibraryOwner) => ({
      label: libraryPersonLabel(person),
      who: person.id === viewerId ? "you" : "other",
    }),
    [viewerId]
  );
}

/** The fields of a version that name who made it. */
type VersionMakerFields = Pick<
  LibraryVersionView,
  "made_by_onyx" | "on_behalf_of" | "created_by"
>;

/** Who made a row's newest version; a folder has no version. */
function newestMaker(row: LibraryChild): VersionMakerFields {
  return {
    made_by_onyx: row.newest_made_by_onyx,
    on_behalf_of: null,
    created_by: row.newest_author ?? null,
  };
}

/**
 * Who made a version, for a message to word: Onyx (for the person it acted
 * for, if known), a person, or no one known.
 */
export type LibraryVersionMaker =
  | { kind: "onyx"; person: LibraryPersonName | null }
  | { kind: "person"; person: LibraryPersonName }
  | { kind: "unknown" };

/**
 * Resolves who made versions. An Onyx version with no on-behalf person
 * names `owner`, so each Onyx version reads the same.
 */
export function useLibraryVersionMaker(
  owner?: LibraryOwner
): (version: VersionMakerFields) => LibraryVersionMaker {
  const nameOf = useLibraryPersonName();
  return useCallback(
    (version: VersionMakerFields): LibraryVersionMaker => {
      if (version.made_by_onyx) {
        const person = version.on_behalf_of ?? owner;
        return { kind: "onyx", person: person ? nameOf(person) : null };
      }
      return version.created_by
        ? { kind: "person", person: nameOf(version.created_by) }
        : { kind: "unknown" };
    },
    [nameOf, owner]
  );
}

/** Who saved a version: "Onyx for" a person, the person, or "Unknown". */
export function useLibraryVersionAuthor(
  owner?: LibraryOwner
): (version: LibraryVersionView) => string {
  const t = useTranslations("library.file.versions");
  const makerOf = useLibraryVersionMaker(owner);
  return useCallback(
    (version: LibraryVersionView) => {
      const maker = makerOf(version);
      if (maker.kind === "unknown") return t("unknownAuthor");
      if (maker.kind === "onyx")
        return maker.person
          ? t("onyxFor", { name: maker.person.label, who: maker.person.who })
          : t("onyx");
      return maker.person.who === "you" ? t("ownAuthor") : maker.person.label;
    },
    [t, makerOf]
  );
}

const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
// Within this many calendar days, a weekday names the day unambiguously.
const WEEKDAY_DAYS = 6;

function startOfDay(date: Date): number {
  return new Date(
    date.getFullYear(),
    date.getMonth(),
    date.getDate()
  ).getTime();
}

/**
 * A row's Modified label: "Just now", "5 min ago", "Today 2:21 PM",
 * "Fri 5:02 PM" within the week, else "Nov 10" (with the year if not this
 * year).
 */
export function useLibraryModifiedLabel(): (
  updatedAt: string,
  now?: Date
) => string {
  const t = useTranslations("library.table.modified");
  const format = useFormatter();
  return useCallback(
    (updatedAt: string, now: Date = new Date()) => {
      const date = new Date(updatedAt);
      // Clamped so clock skew never reads as a future time.
      const elapsed = Math.max(0, now.getTime() - date.getTime());
      if (elapsed < MINUTE_MS) return t("justNow");
      if (elapsed < HOUR_MS)
        return t("minutesAgo", { count: Math.floor(elapsed / MINUTE_MS) });
      const time = format.dateTime(date, {
        hour: "numeric",
        minute: "2-digit",
      });
      const days = Math.round(
        (startOfDay(now) - startOfDay(date)) / (24 * HOUR_MS)
      );
      if (days === 0) return t("today", { time });
      if (days > 0 && days <= WEEKDAY_DAYS)
        return format.dateTime(date, {
          weekday: "short",
          hour: "numeric",
          minute: "2-digit",
        });
      if (date.getFullYear() === now.getFullYear())
        return format.dateTime(date, { month: "short", day: "numeric" });
      return format.dateTime(date, {
        month: "short",
        day: "numeric",
        year: "numeric",
      });
    },
    [format, t]
  );
}

/** The day of a version, as a heading: "Today", "Yesterday" or "Nov 10, 2026". */
export function useLibraryDayLabel(): (at: string, now?: Date) => string {
  const t = useTranslations("library.file.versions");
  const format = useFormatter();
  return useCallback(
    (at: string, now: Date = new Date()) => {
      const date = new Date(at);
      const days = Math.round(
        (startOfDay(now) - startOfDay(date)) / (24 * HOUR_MS)
      );
      if (days === 0) return t("today");
      if (days === 1) return t("yesterday");
      return format.dateTime(date, { dateStyle: "medium" });
    },
    [format, t]
  );
}
