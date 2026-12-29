import {
  useCallback,
  useEffect,
  useEffectEvent,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type SyntheticEvent,
} from "react";
import useSWR, { useSWRConfig, type KeyedMutator } from "swr";
import {
  errorHandlingFetcher,
  FetchError,
  fetchErrorDetail,
  isNotFoundError,
} from "@/lib/fetcher";
import { getTextAroundCursor, type CaretText } from "@/lib/contentEditable";
import {
  detectPickerTrigger,
  flattenSections,
  type PickerEntry,
  type PickerSections,
  type PickerSkill,
  type PickerTrigger,
} from "@/lib/skills/picker";
import {
  closeUnmatched,
  INITIAL_PICKER_SESSION,
  reduceOnEscape,
  reduceOnInput,
  type PickerSession,
} from "@/lib/skills/pickerSession";
import { SWR_KEYS } from "@/lib/swr-keys";
import { sharedValue } from "@/lib/utils";
import type { PluginUsageResponse } from "@onyx-ai/shared/api";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { useTranslations } from "next-intl";
import {
  useCreateModal,
  type DropdownMenuItem,
  type DropdownView,
  type ModalCreationInterface,
  type SelectOption,
} from "@opal/components";
import {
  SvgArrowUpRight,
  SvgCheck,
  SvgChevronLeft,
  SvgHistory,
  SvgLink,
  SvgShare,
  SvgTrash,
  SvgUploadCloud,
  SvgUsers,
} from "@opal/icons";
import { toast, useErrorToast } from "@opal/layouts";
import type { BadgeProps } from "@opal/components";
import { copyText } from "@opal/utils";
import { ConfirmEntityModal } from "@/sections/modals/ConfirmEntityModal";
import { pluginHref, skillHref } from "@/lib/customize/paths";
import { isCustomSkill } from "@/lib/plugins/directory";
import {
  bulkUpdateSkills,
  deletePlugin,
  setSkillEnabled,
  updatePluginShares,
  type PluginShareUpdatePayload,
} from "@/lib/skills/api";
import {
  refreshChangedSkills,
  refreshSkillLists,
  refreshSkillListsChecked,
} from "@/lib/skills/cache";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import { Permission } from "@/lib/types";
import {
  INHERIT,
  INSTALLATION_POLICIES,
  type InheritOption,
} from "@/lib/skills/installationPolicy";
import { skillLimitOf } from "@/lib/skills/limits";
import {
  canManageSkill,
  canShareSkill,
  companyPolicyLevels,
} from "@/lib/skills/sharing";
import type {
  ChatSkill,
  CustomSkill,
  OrganizationLibraryDefaultAccess,
  Skill,
  SkillInstallationPolicy,
  SkillReviewRequest,
  SkillsList,
} from "@/lib/skills/types";

/** How many users used each plugin in chat in the server's usage period, by
 * plugin id, with no entry for an unused plugin. Only a plugin manager can
 * read it: `counts` is undefined when `enabled` is false or the load fails. */
export function usePluginUserCounts(enabled: boolean): {
  counts: ReadonlyMap<string, number> | undefined;
  failed: boolean;
} {
  const { data, error } = useSWR<PluginUsageResponse[], Error>(
    enabled ? SWR_KEYS.pluginUsage : null,
    errorHandlingFetcher
  );
  const counts = useMemo(
    () => data && new Map(data.map((row) => [row.plugin_id, row.users])),
    [data]
  );
  return { counts, failed: Boolean(error) && !data };
}

/** The publish requests that wait for review. Only an organization-wide
 * plugin manager can read them, so `enabled` is false for other users. */
export function useReviewRequests(enabled = true) {
  return useSWR<SkillReviewRequest[], Error>(
    enabled ? SWR_KEYS.pluginReviewRequests : null,
    errorHandlingFetcher
  );
}

/** How many publish requests wait for review, for a user who reviews them.
 * 0 for everyone else. */
export function useSkillReviewRequestCount(): number {
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_PLUGINS);
  return useReviewRequests(isGlobalHolder).data?.length ?? 0;
}

/** The composer takes focus again after each send, so a short interval would
 * fetch the chat skills on almost every turn. */
const CHAT_SKILLS_FOCUS_THROTTLE_MS = 60_000;

export interface ChatSkillEntries {
  /** The skills as `/` picker sections, sorted by name. */
  entries: PickerSections;
  /** Call when the chat input gains focus. Fetches the skills again unless a
   * fetch started within `CHAT_SKILLS_FOCUS_THROTTLE_MS`. Its identity is
   * stable. */
  onInputFocus: () => void;
}

/** The skills that the user's chat agents get (`GET /api/plugins/chat-skills`).
 * Skill changes made in this app fetch them again (`lib/skills/cache.ts`).
 * Changes from elsewhere show after the chat input or the window gains focus,
 * at most once a minute. */
export function useChatSkills({
  builtIns,
  enabled = true,
}: {
  builtIns: boolean;
  /** False skips the request, as on a page that needs no chat names. */
  enabled?: boolean;
}): ChatSkillEntries {
  const { user } = useUser();
  const lastFetchRef = useRef(0);
  const { data, mutate } = useSWR<ChatSkill[]>(
    user && enabled ? SWR_KEYS.chatSkills : null,
    (url: string) => {
      lastFetchRef.current = Date.now();
      return errorHandlingFetcher<ChatSkill[]>(url);
    },
    {
      revalidateOnFocus: true,
      focusThrottleInterval: CHAT_SKILLS_FOCUS_THROTTLE_MS,
    }
  );
  const onInputFocus = useCallback(() => {
    if (Date.now() - lastFetchRef.current < CHAT_SKILLS_FOCUS_THROTTLE_MS)
      return;
    void mutate();
  }, [mutate]);
  const entries = useMemo(
    (): PickerSections => ({
      skills: (data ?? [])
        .filter((skill) => builtIns || skill.built_in_skill_id === null)
        .map(
          (skill): PickerSkill => ({
            kind: "skill",
            name: skill.name,
            source: skill.source,
            description: skill.short_description ?? skill.description,
            path: skill.path,
            pluginId: skill.plugin_id,
            builtInSkillId: skill.built_in_skill_id,
          })
        ),
      integrations: [],
    }),
    [data, builtIns]
  );
  return { entries, onInputFocus };
}

/** The name that picks a plugin's skill in chat, as `@name`, or null when
 * chat does not offer the skill to the user. A built-in's chat skills carry
 * its id as their version. */
export function useChatSkillName(): (
  pluginId: string,
  path: string
) => string | null {
  const { user } = useUser();
  const { data } = useSWR<ChatSkill[]>(
    user ? SWR_KEYS.chatSkills : null,
    errorHandlingFetcher
  );
  return useCallback(
    (pluginId, path) =>
      data?.find(
        (skill) =>
          skill.path === path &&
          (skill.plugin_id ?? skill.version_id) === pluginId
      )?.name ?? null,
    [data]
  );
}

/** The ids of the built-in skills that chat offers. The server leaves out
 * the built-ins whose service is unavailable, and the ones that need the
 * sandbox when the deployment has no chat VMs. */
export function useChatBuiltInSkillIds(): ReadonlySet<string> {
  const { user } = useUser();
  const { data } = useSWR<ChatSkill[]>(
    user ? SWR_KEYS.chatSkills : null,
    errorHandlingFetcher,
    { revalidateOnFocus: false }
  );
  return useMemo(
    () =>
      new Set(
        (data ?? [])
          .filter((skill) => skill.built_in_skill_id !== null)
          .map((skill) => skill.version_id)
      ),
    [data]
  );
}

interface UseEntryPickerOptions {
  /** The character that opens the picker. */
  trigger: string;
  /** Everything the picker can offer. Memoize it: a new identity matches the
   * open query again. */
  entries: PickerSections;
  /** The `entries` that match a query; a module-level function, so its
   * identity is stable. A word that matches none ends the session. */
  filter: (entries: PickerSections, query: string) => PickerSections;
  /** Called when the user picks an entry. The caller replaces `token` (the
   * trigger and its whole word, split at the caret) with the entry, e.g. as a
   * chip. The caret is still where the last input left it. */
  onSelect: (entry: PickerEntry, token: CaretText) => void;
  /** The query can hold single spaces, as a file name can
   * (`detectPickerTrigger`). */
  spaces?: boolean;
  /** Called with the query of the trigger at the caret when it changes: on
   * each input, also when no entry matches, and with null when the caret's
   * word holds no trigger or the session ends. A host that loads its
   * entries per query fetches with it. Memoize it. */
  onQueryChange?: (query: string | null) => void;
}

export interface UseEntryPickerResult {
  open: boolean;
  query: string;
  /** The entries that match `query`. */
  sections: PickerSections;
  anchorRect: DOMRect | null;
  onSelect: (entry: PickerEntry) => void;
  /** Esc: hide the picker until the trigger is deleted. */
  onEscape: () => void;
  /** End the session; the next input in the word can open it again. */
  reset: () => void;
  /** The input's input (or textarea change) handler. */
  onInput: (event: SyntheticEvent<HTMLElement>) => void;
}

/** A collapsed caret in `input`, a contentEditable or a focused textarea. */
function readCaret(input: HTMLElement): { node: Node; offset: number } | null {
  if (input instanceof HTMLTextAreaElement) {
    return document.activeElement === input &&
      input.selectionStart === input.selectionEnd
      ? { node: input, offset: input.selectionStart }
      : null;
  }
  const selection = window.getSelection();
  const range =
    selection && selection.rangeCount > 0 ? selection.getRangeAt(0) : null;
  return range?.collapsed && input.contains(range.startContainer)
    ? { node: range.startContainer, offset: range.startOffset }
    : null;
}

/** Drives the trigger-character entry picker over a contentEditable input or
 * a textarea. The host forwards the input's input events; their
 * `currentTarget` is read for the text around the caret and the caret
 * position. Typing or deleting opens the picker or changes its query, and so
 * can entries that arrive later (see below); a paste or drop ends the
 * session. When `entries` change while open, the query is matched again,
 * and a query that matches nothing closes the picker. When they change
 * without a session, the last input is matched again until a picker opens
 * or is dismissed, so a trigger typed before the entries load opens the
 * picker. Any selection change that leaves the caret elsewhere than the last
 * input put it ends the session and that pending match; leaving the input
 * ends the pending match too. */
export function useEntryPicker({
  trigger,
  entries,
  filter,
  onSelect,
  spaces = false,
  onQueryChange,
}: UseEntryPickerOptions): UseEntryPickerResult {
  const [session, setSession] = useState<PickerSession>(INITIAL_PICKER_SESSION);
  // The latest session, which handlers read before React renders it.
  const sessionRef = useRef(session);
  const caretRef = useRef<{
    input: HTMLElement;
    node: Node;
    offset: number;
  } | null>(null);
  // The last input opened no picker and was not dismissed, so entries that
  // arrive later can still match it.
  const pendingRef = useRef(false);
  const [anchorRect, setAnchorRect] = useState<DOMRect | null>(null);
  const hasEntries = useMemo(
    () => flattenSections(entries).length > 0,
    [entries]
  );

  const commit = useCallback((next: PickerSession) => {
    sessionRef.current = next;
    setSession(next);
  }, []);
  const reportedQueryRef = useRef<string | null>(null);
  const reportQuery = useCallback(
    (query: string | null) => {
      if (!onQueryChange || reportedQueryRef.current === query) return;
      reportedQueryRef.current = query;
      onQueryChange(query);
    },
    [onQueryChange]
  );
  const reset = useCallback(() => {
    pendingRef.current = false;
    reportQuery(null);
    commit(INITIAL_PICKER_SESSION);
  }, [commit, reportQuery]);
  const onEscape = useCallback(() => {
    reportQuery(null);
    commit(reduceOnEscape(sessionRef.current));
  }, [commit, reportQuery]);

  // The text around `caret`, where the last input in `input` left it, or
  // undefined when there is nothing to match.
  const textAtCaret = useCallback(
    (
      input: HTMLElement,
      caret: { node: Node; offset: number } | null
    ): CaretText | null | undefined => {
      if (input instanceof HTMLTextAreaElement) {
        const index = input.selectionStart;
        const tail = input.value.slice(index);
        return {
          before: input.value.slice(0, index),
          after: tail.slice(0, tail.search(/\s|$/)),
        };
      }
      // Reading the text around the caret clones the DOM. Without a
      // session, skip it unless the caret's word can hold the trigger: the
      // word before the caret in its text node holds it, or the word can
      // start in an earlier node.
      if (sessionRef.current.triggerIndex === null) {
        if (!caret) return undefined;
        if (caret.node.nodeType === Node.TEXT_NODE) {
          const before = (caret.node.textContent ?? "").slice(0, caret.offset);
          // A query with spaces can start words before the caret.
          const wordStart = spaces ? 0 : before.search(/\S*$/);
          const startsEarlier =
            wordStart === 0 &&
            (caret.node.previousSibling !== null ||
              caret.node.parentNode !== input);
          if (!startsEarlier && !before.slice(wordStart).includes(trigger))
            return undefined;
        }
      }
      return getTextAroundCursor(input);
    },
    [trigger, spaces]
  );

  const findTrigger = useCallback(
    (text: CaretText | null): PickerTrigger | null =>
      text && detectPickerTrigger(text, trigger, { spaces }),
    [trigger, spaces]
  );

  // Matches `text` and its trigger `match`, read at `caret` in `input`.
  const matchText = useCallback(
    (
      input: HTMLElement,
      caret: { node: Node; offset: number } | null,
      text: CaretText | null,
      match: PickerTrigger | null
    ) => {
      const current = sessionRef.current;
      const next = reduceOnInput(
        current,
        text,
        trigger,
        (query) => filter(entries, query),
        match
      );
      // The menu stays where its trigger opened it, not under the caret,
      // also when the session closed in between.
      if (next.open && current.triggerIndex !== next.triggerIndex) {
        // A textarea anchors at itself. A caret on an empty line has an
        // empty rect, so it anchors at the input too.
        let rect = input.getBoundingClientRect();
        if (caret && !(input instanceof HTMLTextAreaElement)) {
          const range = document.createRange();
          range.setStart(caret.node, caret.offset);
          const caretRect = range.getBoundingClientRect();
          if (
            caretRect.top ||
            caretRect.left ||
            caretRect.width ||
            caretRect.height
          )
            rect = caretRect;
        }
        setAnchorRect(rect);
      }
      commit(next);
    },
    [trigger, filter, entries, commit]
  );

  const matchAtCaret = useCallback(
    (input: HTMLElement, caret: { node: Node; offset: number } | null) => {
      const text = textAtCaret(input, caret);
      if (text !== undefined) matchText(input, caret, text, findTrigger(text));
    },
    [matchText, textAtCaret, findTrigger]
  );

  const onInput = useCallback(
    (event: SyntheticEvent<HTMLElement>) => {
      // A paste, yank or drop is not typing, so like a caret move it closes
      // an open picker and keeps an Esc suppression.
      if (
        event.nativeEvent instanceof InputEvent &&
        /^insertFrom(Paste|Yank|Drop)/.test(event.nativeEvent.inputType)
      ) {
        pendingRef.current = false;
        reportQuery(null);
        if (!sessionRef.current.suppressed) commit(INITIAL_PICKER_SESSION);
        return;
      }
      const input = event.currentTarget;
      const caret = readCaret(input);
      caretRef.current = caret && { input, ...caret };
      if (hasEntries || onQueryChange) {
        const text = textAtCaret(input, caret);
        if (text !== undefined) {
          const match = findTrigger(text);
          // Esc dismissed this trigger's session, so its query loads nothing.
          const current = sessionRef.current;
          const dismissed =
            current.suppressed && match?.triggerIndex === current.triggerIndex;
          reportQuery(match && !dismissed ? match.query : null);
          // Also without entries: a host that loads them per query has
          // none after Esc, and the session must still see its trigger go.
          matchText(input, caret, text, match);
        } else reportQuery(null);
      }
      pendingRef.current =
        !sessionRef.current.open && !sessionRef.current.suppressed;
    },
    [
      hasEntries,
      onQueryChange,
      textAtCaret,
      findTrigger,
      reportQuery,
      matchText,
      commit,
    ]
  );

  const dropPendingMatch = useEffectEvent(() => {
    pendingRef.current = false;
    reportQuery(null);
  });

  // Entries can arrive after the user typed the trigger. New entries match
  // the last input while it opened no picker, was not dismissed, and its
  // input keeps the focus and the caret where it left it.
  useEffect(() => {
    const current = sessionRef.current;
    if (current.open) {
      const sections = filter(entries, current.query);
      commit(
        flattenSections(sections).length > 0
          ? { ...current, sections }
          : closeUnmatched(current)
      );
      // A host that loads entries per query has none while it loads.
      pendingRef.current = !sessionRef.current.open;
      return;
    }
    if (!hasEntries || !pendingRef.current) return;
    const last = caretRef.current;
    const caret = last && readCaret(last.input);
    if (!caret || caret.node !== last?.node || caret.offset !== last.offset) {
      dropPendingMatch();
      return;
    }
    matchAtCaret(last.input, caret);
    pendingRef.current =
      !sessionRef.current.open && !sessionRef.current.suppressed;
  }, [entries, filter, commit, hasEntries, matchAtCaret]);

  // `selectionchange` follows every caret move, including the one an input
  // makes, so only a caret that left the place where the last input put it
  // ends the session and the pending match. Text controls fire it at the
  // element, so listen in the capture phase. Leaving the input also ends the
  // pending match.
  useEffect(() => {
    function handleFocusOut(event: FocusEvent) {
      const input = caretRef.current?.input;
      if (
        !pendingRef.current ||
        !(event.target instanceof Node && input?.contains(event.target))
      )
        return;
      dropPendingMatch();
    }
    function handleSelectionChange() {
      if (!sessionRef.current.open && !pendingRef.current) return;
      const last = caretRef.current;
      const caret = last && readCaret(last.input);
      if (caret && caret.node === last?.node && caret.offset === last.offset)
        return;
      dropPendingMatch();
      if (!sessionRef.current.suppressed) commit(INITIAL_PICKER_SESSION);
    }
    document.addEventListener("selectionchange", handleSelectionChange, true);
    document.addEventListener("focusout", handleFocusOut, true);
    return () => {
      document.removeEventListener(
        "selectionchange",
        handleSelectionChange,
        true
      );
      document.removeEventListener("focusout", handleFocusOut, true);
    };
  }, [commit]);

  const handleSelect = useCallback(
    (entry: PickerEntry) => {
      const current = sessionRef.current;
      if (!current.open) return;
      onSelect(entry, current.token);
      reset();
    },
    [onSelect, reset]
  );

  return {
    open: session.open,
    query: session.query,
    sections: session.sections,
    anchorRect,
    onSelect: handleSelect,
    onEscape,
    reset,
    onInput,
  };
}
/** Sharing with people and groups is allowed for the current user: the admin
 * Sharing setting is on, or the user is an organization-wide skill manager. */
export function useSharingAllowed(): boolean {
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_PLUGINS);
  const { plugin_sharing: sharing } = useSettings();
  return isGlobalHolder || sharing !== false;
}

/** The one set of level labels and help text. ``null`` is "no own setting":
 * a group uses the Organization setting, and a skill uses Default access
 * (``inherit.policy``, when known, is the level it stands for). */
export function useInstallationPolicyCopy() {
  const t = useTranslations("skills.installationPolicy");
  return {
    label: (
      policy: SkillInstallationPolicy | null,
      inherit: InheritOption = { scope: "skill", policy: null }
    ) => {
      if (policy !== null) return t(`${policy}.label`);
      if (inherit.policy === null)
        return t("inherit.label", { scope: inherit.scope });
      return t("inherit.labelWithPolicy", {
        scope: inherit.scope,
        policy: t(`${inherit.policy}.label`),
      });
    },
    description: (
      policy: SkillInstallationPolicy | null,
      scope: InheritOption["scope"] = "skill"
    ) =>
      policy === null
        ? t("inherit.description", { scope })
        : t(`${policy}.description`),
  };
}

interface PolicyOptionsConfig {
  levels?: readonly SkillInstallationPolicy[];
  inherit?: InheritOption;
}

/** The select options of an install setting, with an optional "no own
 * setting" option first. */
export function usePolicyOptions({
  levels = INSTALLATION_POLICIES,
  inherit,
}: PolicyOptionsConfig = {}): SelectOption[] {
  const copy = useInstallationPolicyCopy();
  const options: SelectOption[] = levels.map((policy) => ({
    value: policy,
    title: copy.label(policy),
    description: copy.description(policy),
  }));
  if (!inherit) return options;
  return [
    {
      value: INHERIT,
      title: copy.label(null, inherit),
      description: copy.description(null, inherit.scope),
    },
    ...options,
  ];
}

/** The default access of the Organization library, which only an
 * organization-wide plugin manager reads. */
export function useOrganizationLibraryDefault(enabled: boolean) {
  return useSWR<OrganizationLibraryDefaultAccess, Error>(
    enabled ? SWR_KEYS.organizationLibraryDefaultAccess : null,
    errorHandlingFetcher
  );
}

/** The same, with a toast and a retry when the load fails, for a caller
 * that shows no error of its own. */
export function useAnnouncedOrganizationLibraryDefault(enabled: boolean) {
  const t = useTranslations("admin.skillPublishing.defaultAccess");
  const result = useOrganizationLibraryDefault(enabled);
  const { error, mutate } = result;
  useErrorToast(error, {
    id: "skill-default-access-load-failed",
    message: t("loadFailed"),
    retry: { label: t("retry"), onRetry: () => void mutate() },
  });
  return result;
}

export interface SkillLimitCopy {
  /** The refusal of a 413 SKILL_LIMIT_EXCEEDED error, else the server's
   * detail, else `fallback`. */
  describeError: (error: unknown, fallback: string) => string;
}

export function useSkillLimitCopy(): SkillLimitCopy {
  const t = useTranslations("skills.limit");
  const formatBytes = useFormatBytes();
  const describeError = useCallback(
    (error: unknown, fallback: string) => {
      const limit = skillLimitOf(error);
      if (limit !== null)
        return t("refused", {
          maxSize: formatBytes(limit.max_bytes),
          maxFiles: limit.max_files,
        });
      if (error instanceof FetchError)
        return fetchErrorDetail(error) ?? fallback;
      return error instanceof Error && error.message ? error.message : fallback;
    },
    [t, formatBytes]
  );
  return { describeError };
}

/** The status beside a skill's or plugin's title: Has errors while its
 * version that the user runs has errors, even when it is required; else
 * Required when `required`. */
export function useSkillStatusBadge(): (
  skill: Pick<Skill, "kind" | "is_valid">,
  required?: boolean
) => BadgeProps | undefined {
  const t = useTranslations("customize.detail.status");
  const stateCopy = useTranslations("customize.catalog.state");
  return useCallback(
    (skill, required) => {
      if (skill.is_valid === false)
        return {
          title: t("invalid"),
          color: "warning",
          tooltip: t("invalidTooltip", { kind: skill.kind }),
        };
      if (required) return { title: stateCopy("required"), color: "info" };
      return undefined;
    },
    [t, stateCopy]
  );
}

export interface PluginToggleTarget {
  id: string;
  name: string;
  enabled: boolean;
}

export interface PluginEnablement {
  setEnabled: (item: PluginToggleTarget, enabled: boolean) => Promise<void>;
  isPending: (id: string) => boolean;
  /** The state to show: an in-flight change wins over the loaded one. */
  enabledOf: (item: PluginToggleTarget) => boolean;
}

/** Turns skills on and off, and confirms each plugin install. `onEnabled`
 * gets the skill as the server returns it after a turn on. */
export function usePluginEnablement(
  refresh: KeyedMutator<SkillsList>,
  onEnabled?: (skill: Skill) => void
): PluginEnablement {
  const t = useTranslations("skills");
  const { describeError } = useSkillLimitCopy();
  const { mutate, cache } = useSWRConfig();
  const [pending, setPending] = useState<ReadonlySet<string>>(new Set());
  const [optimistic, setOptimistic] = useState<ReadonlyMap<string, boolean>>(
    new Map()
  );

  async function setEnabled(
    item: PluginToggleTarget,
    enabled: boolean
  ): Promise<void> {
    setPending((current) => new Set([...current, item.id]));
    setOptimistic((current) => new Map(current).set(item.id, enabled));
    try {
      const updated = await setSkillEnabled(item.id, enabled);
      // Every successful plugin install shows a toast that names the plugin.
      if (enabled && updated.kind === "plugin")
        toast.success(t("page.toasts.pluginEnabled", { name: updated.name }));
      if (enabled) onEnabled?.(updated);
      await refresh(
        (current) => {
          if (!current) return current;
          const apply = (skill: Skill): Skill =>
            skill.id === updated.id ? updated : skill;
          return {
            ...current,
            builtins: current.builtins.map(apply),
            customs: current.customs.map(apply),
          };
        },
        { revalidate: false }
      );
      void refreshSkillListsChecked(mutate, cache).then((ok) => {
        if (!ok)
          toast.error(t("page.toasts.refreshFailed", { name: item.name }));
      });
    } catch (error) {
      // Deleted elsewhere: the refreshed list drops it.
      if (isNotFoundError(error)) void refreshSkillLists(mutate);
      toast.error(
        describeError(
          error,
          t(
            enabled ? "page.toasts.enableFailed" : "page.toasts.disableFailed",
            { name: item.name }
          )
        )
      );
    } finally {
      setOptimistic((current) => {
        const next = new Map(current);
        next.delete(item.id);
        return next;
      });
      setPending((current) => {
        const next = new Set(current);
        next.delete(item.id);
        return next;
      });
    }
  }

  return {
    setEnabled,
    isPending: (id) => pending.has(id),
    enabledOf: (item) => optimistic.get(item.id) ?? item.enabled,
  };
}

/** Refreshes the skill lists after a change, and reports a failed refresh. */
export function useRefreshPluginLists(): () => void {
  const t = useTranslations("skills");
  const { mutate, cache } = useSWRConfig();
  return () => {
    void refreshSkillListsChecked(mutate, cache).then((ok) => {
      if (!ok) toast.error(t("page.toasts.listRefreshFailed"));
    });
  };
}

/** Refreshes the skill lists and the cache of each skill in
 * `savedSkillIds` when a chat tool call saves a skill. A message owns it,
 * not the call's step, because a folded timeline does not mount its steps. */
export function useRefreshSavedSkills(savedSkillIds: readonly string[]): void {
  const { mutate } = useSWRConfig();
  const savedKey = savedSkillIds.join(",");
  useEffect(() => {
    if (savedKey)
      void refreshChangedSkills(mutate, [...new Set(savedKey.split(","))]);
  }, [savedKey, mutate]);
}

/** What the selected rows are: the copy names them. */
export type PluginNoun = "skill" | "plugin";

interface PluginDeleteOptions {
  noun: PluginNoun;
  /** Runs after the delete and before the list refresh. */
  onDeleted?: (skill: Pick<Skill, "id" | "name">) => void | Promise<void>;
}

export interface PluginDelete {
  /** Asks the user to confirm the delete of the skill or plugin. */
  ask: (skill: Pick<Skill, "id" | "name">) => void;
  /** The confirmation, while it is open. */
  modal: ReactNode;
}

/** Deletes one skill or plugin after the user confirms, drops it from the
 * user's skill list, refreshes the skill lists and toasts the result. */
export function usePluginDelete({
  noun,
  onDeleted,
}: PluginDeleteOptions): PluginDelete {
  const skillCopy = useTranslations("skills.editor");
  const pluginCopy = useTranslations("plugins.member.detail.remove");
  const refreshLists = useRefreshPluginLists();
  const { mutate } = useSWRConfig();
  const [deleting, setDeleting] = useState(false);
  const [asked, setAsked] = useState<Pick<Skill, "id" | "name"> | null>(null);

  async function remove(skill: Pick<Skill, "id" | "name">): Promise<void> {
    if (deleting) return;
    setDeleting(true);
    try {
      await deletePlugin(skill.id);
      // Drop the row now, so a slow or failed refresh does not show it.
      await mutate<SkillsList>(
        SWR_KEYS.userSkills,
        (current) =>
          current && {
            ...current,
            customs: current.customs.filter((item) => item.id !== skill.id),
          },
        { revalidate: false }
      );
      setAsked(null);
      await onDeleted?.(skill);
      refreshLists();
      toast.success(
        noun === "plugin"
          ? pluginCopy("done", { name: skill.name })
          : skillCopy("toasts.deleted", { name: skill.name })
      );
    } catch (failure) {
      const fallback =
        noun === "plugin"
          ? pluginCopy("failed")
          : skillCopy("toasts.deleteFailed");
      toast.error(
        failure instanceof FetchError
          ? (fetchErrorDetail(failure) ?? fallback)
          : failure instanceof Error && failure.message
            ? failure.message
            : fallback
      );
    } finally {
      setDeleting(false);
    }
  }

  return {
    ask: setAsked,
    modal: asked && (
      <ConfirmEntityModal
        danger
        entityType={
          noun === "plugin"
            ? pluginCopy("entityType")
            : skillCopy("deleteModal.entityType")
        }
        entityName={asked.name}
        additionalDetails={
          noun === "plugin"
            ? pluginCopy("description")
            : skillCopy("delete.description")
        }
        actionButtonText={
          noun === "plugin"
            ? pluginCopy(deleting ? "pending" : "submit")
            : skillCopy(
                deleting ? "deleteModal.pendingLabel" : "deleteModal.label"
              )
        }
        onClose={() => {
          if (!deleting) setAsked(null);
        }}
        onSubmit={() => void remove(asked)}
      />
    ),
  };
}

export type BulkPluginAction = "share" | "delete";

export interface PluginBulkFailure {
  name: string;
  detail: string;
}

interface PluginBulkSelectionOptions {
  items: readonly CustomSkill[];
  enablement: Pick<PluginEnablement, "isPending" | "enabledOf">;
  noun: PluginNoun;
}

export interface PluginBulkSelection {
  selectedIds: ReadonlySet<string>;
  select: (ids: ReadonlySet<string>) => void;
  /** The selected skills, with the enabled state to show. */
  selectedItems: CustomSkill[];
  /** The skills the delete confirm lists. */
  deleteTargets: CustomSkill[];
  canShareSelected: boolean;
  busy: boolean;
  /** A bulk action or a row toggle of the selection is in flight. */
  locked: boolean;
  /** A bulk action or a row toggle of the delete targets is in flight. */
  deleteLocked: boolean;
  failures: PluginBulkFailure[];
  failuresTitle: string;
  sharingOpen: boolean;
  setSharingOpen: (open: boolean) => void;
  deleteModal: ModalCreationInterface;
  /** Opens the delete confirm for exactly these skills. */
  confirmDelete: (items: CustomSkill[]) => void;
  run: (
    action: BulkPluginAction,
    sharing?: PluginShareUpdatePayload
  ) => Promise<void>;
}

/** Selection plus bulk share and delete requests for an
 * admin table of skills or plugins. */
export function usePluginBulkSelection({
  items,
  enablement,
  noun,
}: PluginBulkSelectionOptions): PluginBulkSelection {
  const bulkCopy = useTranslations("skills.bulk");
  const pluginNounCopy = useTranslations("plugins.bulk");
  const nounCopy = noun === "plugin" ? pluginNounCopy : bulkCopy;
  const listCopy = useTranslations("skills");
  const { mutate, cache } = useSWRConfig();
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(
    new Set()
  );
  const [busy, setBusy] = useState(false);
  const [sharingOpen, setSharingOpen] = useState(false);
  const deleteModal = useCreateModal();
  const [failures, setFailures] = useState<PluginBulkFailure[]>([]);
  const [failedAction, setFailedAction] = useState<BulkPluginAction>("share");

  const selectedItems = items
    .filter((item) => selectedIds.has(item.id))
    .map((item) => ({ ...item, enabled: enablement.enabledOf(item) }));
  // A skill deleted elsewhere leaves the list but may stay in the selection.
  const listedSelectedIds = useMemo(
    () =>
      new Set(
        items.filter((item) => selectedIds.has(item.id)).map((item) => item.id)
      ),
    [items, selectedIds]
  );
  // A search or filter keeps the selected rows that stay listed and drops
  // the others, so they do not come back selected.
  useEffect(() => {
    if (listedSelectedIds.size !== selectedIds.size)
      setSelectedIds(listedSelectedIds);
  }, [listedSelectedIds, selectedIds]);
  // Snapshotted on open: the selection clears when the delete lands, while
  // the card still fades out.
  const [deleteTargets, setDeleteTargets] = useState<CustomSkill[]>([]);
  const canShareSelected =
    selectedItems.length > 0 && selectedItems.every(canShareSkill);
  // A row toggle still in flight must settle before a bulk action may race it.
  const locked =
    busy || selectedItems.some((item) => enablement.isPending(item.id));
  // Delete races only a toggle of the skills it deletes, not of the selection.
  const deleteLocked =
    busy || deleteTargets.some((item) => enablement.isPending(item.id));

  async function run(
    action: BulkPluginAction,
    sharing?: PluginShareUpdatePayload
  ) {
    // Delete acts on exactly the skills its confirm listed.
    const targets = action === "delete" ? deleteTargets : selectedItems;
    if (action === "delete" ? deleteLocked : locked) return;
    if (targets.length === 0) return;
    setBusy(true);
    setFailures([]);
    try {
      const skill_ids = targets.map((item) => item.id);
      const result = await bulkUpdateSkills(
        action === "share"
          ? { action, skill_ids, sharing: sharing ?? {} }
          : { action, skill_ids }
      );
      if (action === "delete") {
        // A row delete may target a skill outside the selection.
        const deleted = new Set(result.succeeded);
        setSelectedIds(
          (current) => new Set([...current].filter((id) => !deleted.has(id)))
        );
        // Drop the deleted skills now, so a failed refresh does not show them.
        await mutate<SkillsList>(
          SWR_KEYS.userSkills,
          (current) =>
            current && {
              ...current,
              customs: current.customs.filter(
                (skill) => !deleted.has(skill.id)
              ),
            },
          { revalidate: false }
        );
      } else {
        setSelectedIds(
          new Set(result.failed.map((failure) => failure.skill_id))
        );
      }
      // Names come from the request targets: a skill deleted elsewhere in the
      // meantime is gone from the refreshed list but must still be reported.
      setFailedAction(action);
      setFailures(
        result.failed.map((failure) => ({
          name:
            targets.find((item) => item.id === failure.skill_id)?.name ??
            failure.skill_id,
          detail: failure.detail,
        }))
      );
      if (result.succeeded.length)
        toast.success(
          nounCopy(action === "delete" ? "deleted" : "updated", {
            count: result.succeeded.length,
          })
        );
      if (result.failed.length)
        toast.error(
          nounCopy(action === "delete" ? "deleteFailure" : "partialFailure", {
            count: result.failed.length,
          })
        );
      // Another action's dialog may have opened while this one ran.
      if (action === "share") setSharingOpen(false);
      if (action === "delete") deleteModal.toggle(false);
      if (!(await refreshSkillListsChecked(mutate, cache)))
        toast.error(listCopy("page.toasts.listRefreshFailed"));
    } catch (error) {
      toast.error(error instanceof Error ? error.message : nounCopy("failed"));
    } finally {
      setBusy(false);
    }
  }

  function confirmDelete(targets: CustomSkill[]) {
    setDeleteTargets(targets);
    deleteModal.toggle(true);
  }

  return {
    selectedIds: listedSelectedIds,
    select: setSelectedIds,
    selectedItems,
    deleteTargets,
    canShareSelected,
    busy,
    locked,
    deleteLocked,
    failures,
    failuresTitle: nounCopy(
      failedAction === "delete" ? "deleteFailure" : "partialFailure",
      { count: failures.length }
    ),
    sharingOpen,
    setSharingOpen,
    deleteModal,
    confirmDelete,
    run,
  };
}

interface InstallationMenuItemOptions {
  disabled?: boolean;
  onSelect: (policy: SkillInstallationPolicy | null) => void;
}

/** The Install setting item of an admin menu, with its submenu of levels,
 * for one skill or a selection of skills. A level that every skill has shows
 * a check. */
export function useInstallationMenuItem(): (
  skills: readonly CustomSkill[],
  options: InstallationMenuItemOptions
) => DropdownMenuItem {
  const shareCopy = useTranslations("skills.modals.share");
  const policyCopy = useInstallationPolicyCopy();
  return (skills, { disabled, onSelect }) => {
    const current = sharedValue(
      skills.map((skill) => skill.installation_policy)
    );
    const inherit = {
      scope: "skill" as const,
      policy:
        sharedValue(skills.map((skill) => skill.default_installation_policy)) ??
        null,
    };
    const effective = sharedValue(
      skills.map(
        (skill) =>
          skill.installation_policy ?? skill.default_installation_policy
      )
    );
    const choices: (SkillInstallationPolicy | null)[] = [
      null,
      ...companyPolicyLevels(
        skills.some((skill) => skill.public_permission !== null),
        current ?? null
      ),
    ];
    const view: DropdownView = {
      items: [
        {
          kind: "action",
          id: "back",
          icon: SvgChevronLeft,
          title: shareCopy("installation.title"),
          onSelect: (views) => views.pop(),
        },
        ...choices.map(
          (policy): DropdownMenuItem => ({
            kind: "action",
            id: `installation-${policy ?? "inherit"}`,
            icon: policy === current ? SvgCheck : undefined,
            title: policyCopy.label(policy, inherit),
            description: policyCopy.description(policy),
            onSelect: () => onSelect(policy),
          })
        ),
      ],
    };
    return {
      kind: "action",
      id: "installation",
      icon: SvgUsers,
      title: shareCopy("installation.title"),
      description:
        effective === undefined || effective === null
          ? undefined
          : policyCopy.label(effective),
      disabled,
      onSelect: (views) => views.push(view),
    };
  };
}

interface AdminRowMenuOptions {
  noun: PluginNoun;
  /** The plugin of a row that is one skill of a plugin. That row only opens. */
  pluginOf: (skill: Skill) => string | null;
  onOpen: (skill: Skill) => void;
  onShare: (skill: CustomSkill) => void;
  onDelete: (skill: CustomSkill) => void;
  /** Opens the upload of a new version. Left out, the menu has no such item. */
  onUploadVersion?: (skill: CustomSkill) => void;
  /** Opens the versions of the row. Left out, the menu has no such item. */
  onOpenVersions?: (skill: CustomSkill) => void;
}

/** The "…" menu of a row of an admin table of skills or plugins. */
export function useAdminRowMenu({
  noun,
  pluginOf,
  onOpen,
  onShare,
  onDelete,
  onUploadVersion,
  onOpenVersions,
}: AdminRowMenuOptions): (skill: Skill) => DropdownMenuItem[] {
  const t = useTranslations("skills.adminTable");
  const installationItem = useInstallationMenuItem();
  const listCopy = useTranslations("skills");
  const { describeError } = useSkillLimitCopy();
  const { mutate, cache } = useSWRConfig();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  // The rows whose install setting saves or loads again. A row shows its old
  // level until the lists load, so its menu takes no other choice until then.
  const [saving, setSaving] = useState<ReadonlySet<string>>(new Set());

  async function setInstallation(
    skill: CustomSkill,
    policy: SkillInstallationPolicy | null
  ): Promise<void> {
    if (policy === skill.installation_policy) return;
    setSaving((current) => new Set([...current, skill.id]));
    try {
      await updatePluginShares(skill.id, { installation_policy: policy });
      toast.success(t("installation.saved", { name: skill.name }));
      if (!(await refreshSkillListsChecked(mutate, cache)))
        toast.error(listCopy("page.toasts.listRefreshFailed"));
    } catch (error) {
      toast.error(
        describeError(error, t("installation.failed", { name: skill.name }))
      );
    } finally {
      setSaving((current) => {
        const next = new Set(current);
        next.delete(skill.id);
        return next;
      });
    }
  }

  async function copyLink(skill: Skill): Promise<void> {
    const href = noun === "plugin" ? pluginHref(skill.id) : skillHref(skill.id);
    try {
      await copyText(new URL(href, window.location.origin).href);
    } catch {
      toast.error(t("copyLink.failed"));
      return;
    }
    toast.success(t("copyLink.copied"));
  }

  return (skill) => {
    const open: DropdownMenuItem = {
      kind: "action",
      id: "open",
      icon: SvgArrowUpRight,
      title: t("viewDetails"),
      onSelect: () => onOpen(skill),
    };
    // A built-in cannot change, and a plugin's skill changes with its plugin.
    if (!isCustomSkill(skill) || pluginOf(skill) !== null) return [open];
    const manages = canManageSkill(skill);
    const shares = canShareSkill(skill);
    const items: DropdownMenuItem[] = [open];
    // A synced plugin gets its versions from its repository.
    if (onUploadVersion && manages && !skill.content_locked)
      items.push({
        kind: "action",
        id: "upload-version",
        icon: SvgUploadCloud,
        title: t("uploadVersion"),
        onSelect: () => onUploadVersion(skill),
      });
    if (onOpenVersions && manages)
      items.push({
        kind: "action",
        id: "versions",
        icon: SvgHistory,
        title: t("versionHistory"),
        onSelect: () => onOpenVersions(skill),
      });
    // The server takes no install setting for a personal marketplace's plugin.
    if (isOrganizationManager && shares)
      items.push(
        installationItem([skill], {
          disabled: saving.has(skill.id),
          onSelect: (policy) => void setInstallation(skill, policy),
        })
      );
    if (shares)
      items.push({
        kind: "action",
        id: "share",
        icon: SvgShare,
        title: t("share"),
        onSelect: () => onShare(skill),
      });
    items.push(
      {
        kind: "action",
        id: "copy-link",
        icon: SvgLink,
        title: t("copyLink.label"),
        onSelect: () => void copyLink(skill),
      },
      {
        kind: "group",
        items: [
          {
            kind: "action",
            id: "delete",
            icon: SvgTrash,
            title: t("delete"),
            danger: true,
            disabled: !skill.can_delete,
            onSelect: () => onDelete(skill),
          },
        ],
      }
    );
    return items;
  };
}
