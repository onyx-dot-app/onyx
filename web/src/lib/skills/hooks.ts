import {
  useCallback,
  useMemo,
  useRef,
  useState,
  type SyntheticEvent,
} from "react";
import useSWR, { useSWRConfig, type KeyedMutator } from "swr";
import { useEventListener } from "@opal/hooks";
import {
  errorHandlingFetcher,
  FetchError,
  fetchErrorDetail,
  isNotFoundError,
} from "@/lib/fetcher";
import { getTextAroundCursor, type CaretText } from "@/lib/contentEditable";
import {
  flattenSections,
  type PickerEntry,
  type PickerSections,
  type PickerSkill,
} from "@/lib/skills/picker";
import {
  INITIAL_PICKER_SESSION,
  reduceOnEscape,
  reduceOnInput,
  type PickerSession,
} from "@/lib/skills/pickerSession";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { useTranslations } from "next-intl";
import {
  useCreateModal,
  type ModalCreationInterface,
  type SelectOption,
} from "@opal/components";
import { toast } from "@opal/layouts";
import {
  bulkUpdateSkills,
  deletePlugin,
  setSkillEnabled,
  type PluginShareUpdatePayload,
} from "@/lib/skills/api";
import {
  refreshSkillLists,
  refreshSkillListsChecked,
} from "@/lib/skills/cache";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import { PluginPublishingPolicy } from "@/lib/settings/types";
import { Permission } from "@/lib/types";
import {
  INHERIT,
  INSTALLATION_POLICIES,
  type InheritOption,
} from "@/lib/skills/installationPolicy";
import { skillLimitOf } from "@/lib/skills/limits";
import { canShareSkill } from "@/lib/skills/sharing";
import type {
  ChatSkill,
  CustomSkill,
  Skill,
  SkillInstallationPolicy,
  SkillNameInUse,
  SkillReviewRequest,
  SkillsList,
} from "@/lib/skills/types";

export type PublishAction = "publish" | "review" | "off";

/** What publishing a skill does for the current user. */
export function usePublishAction(): PublishAction {
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_PLUGINS);
  const { plugin_publishing: policy } = useSettings();
  if (isGlobalHolder) return "publish";
  if (policy === PluginPublishingPolicy.REQUIRES_REVIEW) return "review";
  if (policy === PluginPublishingPolicy.OFF) return "off";
  return "publish";
}

/** How many publish requests wait for review, for a user who reviews them;
 * 0 for everyone else. Shares its cache with the review list. */
export function useSkillReviewRequestCount(): number {
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_PLUGINS);
  const { data } = useSWR<SkillReviewRequest[]>(
    isGlobalHolder ? SWR_KEYS.pluginReviewRequests : null,
    errorHandlingFetcher
  );
  return data?.length ?? 0;
}

/** The composer takes focus again after each send, so a short interval would
 * fetch the chat skills on almost every turn. */
const CHAT_SKILLS_FOCUS_THROTTLE_MS = 60_000;

export interface ChatSkillEntries {
  /** The skills as `@` picker sections, sorted by name. */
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
}: {
  builtIns: boolean;
}): ChatSkillEntries {
  const { user } = useUser();
  // When the last fetch started, from any trigger.
  const lastFetchRef = useRef(0);
  const { data, mutate } = useSWR<ChatSkill[]>(
    user ? SWR_KEYS.chatSkills : null,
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
            pluginId: skill.plugin_id,
          })
        ),
      apps: [],
      mcpServers: [],
    }),
    [data, builtIns]
  );
  return { entries, onInputFocus };
}

/** The ids of the built-in skills that chat offers. The server leaves out
 * the built-ins whose service is unavailable, and all of them when the
 * deployment has no chat VMs. */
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

interface StoredPickerSession {
  session: PickerSession;
  entries: PickerSections;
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
 * position. Only typing or deleting opens the picker or changes its query; a
 * paste or drop ends the session. Any selection change that leaves the caret
 * elsewhere than the last input put it ends the session. When `entries`
 * change while open, the query is matched again, and a query that matches
 * nothing ends the session. */
export function useEntryPicker({
  trigger,
  entries,
  filter,
  onSelect,
}: UseEntryPickerOptions): UseEntryPickerResult {
  // The session and the `entries` it was matched against.
  const [stored, setStored] = useState<StoredPickerSession>({
    session: INITIAL_PICKER_SESSION,
    entries,
  });
  // The latest stored session, which handlers read before React renders it.
  const storedRef = useRef(stored);
  // The input and where its last input left the caret.
  const caretRef = useRef<{
    input: HTMLElement;
    node: Node;
    offset: number;
  } | null>(null);
  const [anchorRect, setAnchorRect] = useState<DOMRect | null>(null);
  const hasEntries = useMemo(
    () => flattenSections(entries).length > 0,
    [entries]
  );
  // Entries can change while open, for example on revalidation.
  const currentSession = useCallback(
    (state: StoredPickerSession): PickerSession => {
      if (state.entries === entries || !state.session.open)
        return state.session;
      const sections = filter(entries, state.session.query);
      return flattenSections(sections).length > 0
        ? { ...state.session, sections }
        : INITIAL_PICKER_SESSION;
    },
    [entries, filter]
  );
  const session = useMemo(
    () => currentSession(stored),
    [currentSession, stored]
  );

  const commit = useCallback(
    (next: PickerSession) => {
      const nextStored = { session: next, entries };
      storedRef.current = nextStored;
      setStored(nextStored);
    },
    [entries]
  );
  const reset = useCallback(() => commit(INITIAL_PICKER_SESSION), [commit]);
  const onEscape = useCallback(
    () => commit(reduceOnEscape(currentSession(storedRef.current))),
    [commit, currentSession]
  );

  const onInput = useCallback(
    (event: SyntheticEvent<HTMLElement>) => {
      if (!hasEntries) return;
      const current = currentSession(storedRef.current);
      // A paste, yank or drop is not typing, so like a caret move it closes
      // an open picker and keeps an Esc suppression.
      if (
        event.nativeEvent instanceof InputEvent &&
        /^insertFrom(Paste|Yank|Drop)/.test(event.nativeEvent.inputType)
      ) {
        if (current.open) commit(INITIAL_PICKER_SESSION);
        return;
      }
      const input = event.currentTarget;
      let text: CaretText | null;
      if (input instanceof HTMLTextAreaElement) {
        const caret = input.selectionStart;
        const tail = input.value.slice(caret);
        text = {
          before: input.value.slice(0, caret),
          after: tail.slice(0, tail.search(/\s|$/)),
        };
      } else {
        // Reading the text around the caret clones the DOM. Without a
        // session, skip it unless the caret's word can hold the trigger: the
        // word before the caret in its text node holds it, or the word can
        // start in an earlier node.
        if (current.triggerIndex === null) {
          const caret = readCaret(input);
          if (!caret) return;
          if (caret.node.nodeType === Node.TEXT_NODE) {
            const before = (caret.node.textContent ?? "").slice(
              0,
              caret.offset
            );
            const wordStart = before.search(/\S*$/);
            const startsEarlier =
              wordStart === 0 &&
              (caret.node.previousSibling !== null ||
                caret.node.parentNode !== input);
            if (!startsEarlier && !before.slice(wordStart).includes(trigger))
              return;
          }
        }
        text = getTextAroundCursor(input);
      }
      const next = reduceOnInput(current, text, trigger, (query) =>
        filter(entries, query)
      );
      if (next.open) {
        const caret = readCaret(input);
        caretRef.current = caret && { input, ...caret };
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
    [hasEntries, currentSession, trigger, filter, entries, commit]
  );

  // `selectionchange` follows every caret move, including the one an input
  // makes, so only a caret that left the place where the last input put it
  // ends the session. Text controls fire it at the element, so listen in the
  // capture phase.
  useEventListener(
    session.open && typeof document !== "undefined" ? document : null,
    "selectionchange",
    () => {
      const last = caretRef.current;
      const caret = last && readCaret(last.input);
      if (caret && caret.node === last?.node && caret.offset === last.offset)
        return;
      commit(INITIAL_PICKER_SESSION);
    },
    { capture: true }
  );

  const handleSelect = useCallback(
    (entry: PickerEntry) => {
      const current = currentSession(storedRef.current);
      if (!current.open) return;
      onSelect(entry, current.token);
      reset();
    },
    [currentSession, onSelect, reset]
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

/** Why a skill that is on does not load: another skill keeps its name. */
export function useNameInUseCopy(): (nameInUse: SkillNameInUse) => string {
  const t = useTranslations("customize.plugins");
  return useCallback(
    (nameInUse: SkillNameInUse) =>
      t("nameInUse", {
        name: nameInUse.name,
        plugin: nameInUse.used_by_plugin,
        source: nameInUse.used_by_source,
      }),
    [t]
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

/** Turns skills on and off. `onEnabled` gets the skill as the server returns
 * it after a turn on. */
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
      if (enabled) onEnabled?.(updated);
      await refresh(
        (current) => {
          if (!current) return current;
          const apply = (skill: Skill): Skill =>
            skill.id === updated.id ? updated : skill;
          return {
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

/** What the selected rows are: the copy names them. */
export type PluginNoun = "skill" | "plugin";

interface PluginDeleteOptions {
  noun: PluginNoun;
  /** Runs after the delete and before the list refresh. */
  onDeleted?: (skill: Pick<Skill, "id" | "name">) => Promise<void>;
}

export interface PluginDelete {
  deleting: boolean;
  /** Tells whether the skill was deleted. */
  remove: (skill: Pick<Skill, "id" | "name">) => Promise<boolean>;
}

/** Deletes one skill or plugin, refreshes the skill lists and toasts the
 * result. */
export function usePluginDelete({
  noun,
  onDeleted,
}: PluginDeleteOptions): PluginDelete {
  const skillCopy = useTranslations("skills.editor.toasts");
  const pluginCopy = useTranslations("plugins.member.detail.remove");
  const refreshLists = useRefreshPluginLists();
  const [deleting, setDeleting] = useState(false);

  async function remove(skill: Pick<Skill, "id" | "name">): Promise<boolean> {
    if (deleting) return false;
    setDeleting(true);
    try {
      await deletePlugin(skill.id);
      await onDeleted?.(skill);
      refreshLists();
      toast.success(
        noun === "plugin"
          ? pluginCopy("done", { name: skill.name })
          : skillCopy("deleted", { name: skill.name })
      );
      return true;
    } catch (failure) {
      const fallback =
        noun === "plugin" ? pluginCopy("failed") : skillCopy("deleteFailed");
      toast.error(
        failure instanceof FetchError
          ? (fetchErrorDetail(failure) ?? fallback)
          : failure instanceof Error && failure.message
            ? failure.message
            : fallback
      );
      return false;
    } finally {
      setDeleting(false);
    }
  }

  return { deleting, remove };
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
  /** Clears the selection and the failure report, as a filter change must. */
  reset: () => void;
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
  // The strings that name the rows say "plugin" or "skill".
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
      // The report sits at the top of the list, out of view of a row menu.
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
    reset: () => {
      setSelectedIds(new Set());
      setFailures([]);
    },
  };
}
