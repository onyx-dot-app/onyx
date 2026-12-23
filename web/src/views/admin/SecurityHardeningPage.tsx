"use client";

import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import useSWR, { mutate } from "swr";
import { useAuthTypeMetadata } from "@/lib/auth/hooks";
import { errorHandlingFetcher, parseErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { NEXT_PUBLIC_CLOUD_ENABLED } from "@/lib/constants";
import { InputNumber } from "@opal/components";
import { InputSingleSelect } from "@opal/components";
import {
  ConfirmationModalLayout,
  Content,
  InputColumns,
  InputHorizontal,
  InputVertical,
  Section,
  SettingsLayouts,
  toast,
} from "@opal/layouts";
import {
  Button,
  Card,
  Fold,
  InputTypeInTag,
  InputTypeIn,
  InputSwitch,
  MessageCard,
  Text,
  type TagItem,
  useCreateModal,
} from "@opal/components";
import { Disabled } from "@opal/core";
import { SvgAlertTriangle, SvgLock } from "@opal/icons";
import { markdown } from "@opal/utils";
import { isValidEmailDomain } from "@/lib/sso/utils";
import {
  useLoadPasswordLoginHandoff,
  usePasswordLoginHandoff,
  useSSOProviders,
  useSSOSignInLocks,
} from "@/lib/sso/hooks";
import StrandedUsersCard from "@/sections/sso/StrandedUsersCard";
import { useSettings } from "@/lib/settings/hooks";
import { useCurrentUser } from "@/lib/users/hooks";
import { usePlaygroundRestriction } from "@/lib/playground/hooks";
import { PlaygroundRestrictedFeature } from "@/lib/playground/types";
import { usePlans, useTierAtLeast } from "@/lib/tiers/hooks";
import { QueryHistoryType, Settings, toSettings } from "@/lib/settings/types";
import { Tier } from "@/lib/tiers/types";
import { updateAdminSettings } from "@/lib/settings/svc";
import RetentionField from "@/views/admin/RetentionField";
import AuditLogsSection from "@/views/admin/AuditLogsSection";
import type { RichStr } from "@opal/types";
import type {
  IncognitoAvailability,
  IncognitoRecordMode,
  SecuritySettings,
  SSRFProtectionLevel,
} from "@/lib/types";
import SalesActionButton from "@/sections/playground-sales/SalesActionButton";

const route = ADMIN_ROUTES.SECURITY_HARDENING;

const SPECIAL_PASSWORD_CHARACTERS = "!@#$%^&*()_+-=[]{}|;:,.<>?";
// The limits of the backend (onyx/server/security/models.py).
const PASSWORD_MAX_LENGTH_FLOOR = 4;
const PASSWORD_LENGTH_CAP = 256;

// A length that the admin types, until its field settles (blur, Enter or a
// stepper). It saves then, not on each keystroke: a half-typed number is not a
// value the admin chose. `undefined` when the field is not in edit.
interface PasswordLengthEdits {
  min?: number | null;
  max?: number | null;
}

// Write shape: a partial patch. The backend treats only the keys present in the
// PUT body as explicit overrides; absent keys keep their stored value, while an
// explicit `null` clears an override back to the env default (see
// `SecuritySettingsOverrides` + `present_keys` in the backend).
type SecuritySettingsUpdate = {
  [K in keyof SecuritySettings]?: SecuritySettings[K] | null;
};

interface ToggleRowProps {
  title: string;
  description?: string | RichStr;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  disabledTooltip?: string | RichStr;
}

function ToggleRow({
  title,
  description,
  checked,
  onCheckedChange,
  disabled,
  disabledTooltip,
}: ToggleRowProps) {
  return (
    <InputHorizontal
      title={title}
      description={description}
      withLabel
      disabled={disabled}
      disabledTooltip={disabledTooltip}
    >
      <InputSwitch checked={checked} onCheckedChange={onCheckedChange} />
    </InputHorizontal>
  );
}

interface JwtTextRowProps {
  title: string | RichStr;
  description: string | RichStr;
  value: string;
  placeholder: string;
  pinned: boolean;
  onCommit: (value: string) => Promise<void>;
}

function JwtTextRow({
  title,
  description,
  value,
  placeholder,
  pinned,
  onCommit,
}: JwtTextRowProps) {
  const t = useTranslations("admin.security");
  const [text, setText] = useState(value);
  // The revision bump resyncs after a commit settles even when `value` did not
  // move, e.g. a failed clear where the optimistic patch drops nulls. A focused
  // field is being edited, so the resync waits for the next blur.
  const [revision, setRevision] = useState(0);
  const [focused, setFocused] = useState(false);
  // Commit only text the user typed this focus. A frozen unedited field must
  // not overwrite a value that moved underneath it (another tab, env change).
  const dirty = useRef(false);
  useEffect(() => {
    if (!focused) setText(value);
  }, [value, revision, focused]);

  if (pinned) {
    // An input promises editability. A pinned value is display-only.
    return (
      <InputVertical
        title={title}
        subDescription={t("jwt.pinnedField.description")}
        withLabel
      >
        <Text font="main-ui-body" color="text-03">
          {value}
        </Text>
      </InputVertical>
    );
  }

  return (
    <InputVertical title={title} subDescription={description} withLabel>
      <InputTypeIn
        value={text}
        placeholder={placeholder}
        onChange={(e) => {
          dirty.current = true;
          setText(e.target.value);
        }}
        onFocus={() => {
          dirty.current = false;
          setFocused(true);
        }}
        onBlur={async () => {
          setFocused(false);
          const next = text.trim();
          if (!dirty.current || next === value) return;
          dirty.current = false;
          await onCommit(next);
          setRevision((r) => r + 1);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.currentTarget.blur();
        }}
      />
    </InputVertical>
  );
}

export default function SecurityHardeningPage() {
  const t = useTranslations("admin.security");
  const tInputSelect = useTranslations("common.inputSelect");
  const adminRouteTitle = useAdminRouteTitle();
  const isMultiTenant = NEXT_PUBLIC_CLOUD_ENABLED;
  // Groups and perm sync are Enterprise, so the restriction is meaningless below.
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const plans = usePlans();
  const { authTypeMetadata, isLoading: authTypeLoading } =
    useAuthTypeMetadata();
  const isSingleTenantRuntime =
    !authTypeLoading && authTypeMetadata?.multiTenant === false;
  // The kill switch only enforces on single-tenant deployments, so the
  // card hides where the backend would refuse the save.
  const showPasswordLockdown = !isMultiTenant && isSingleTenantRuntime;

  const { data: settings, error: settingsError } = useSWR<SecuritySettings>(
    SWR_KEYS.adminSecuritySettings,
    errorHandlingFetcher
  );

  // Mirrors the backend rule in onyx/server/security/store.py: password login
  // cannot go off while no SSO provider is enabled. Not locked until the
  // providers load, and never for turning password login back on.
  const { data: ssoProviders } = useSSOProviders();
  const passwordLockdownNeedsProvider =
    settings?.password_auth_enabled === true &&
    ssoProviders !== undefined &&
    !ssoProviders.some((provider) => provider.enabled);

  // Mirrors the admin rule in the same store: password login cannot go off
  // while no admin signs in through an enabled SSO provider.
  const { data: signInLocks, mutate: mutateSignInLocks } = useSSOSignInLocks();
  // The admin on this page must have another way in.
  const passwordLockdownLocksYouOut =
    settings?.password_auth_enabled === true &&
    signInLocks?.self_lockout_password_login === true;
  // Turning the restriction on puts the saved list in force. The admin on
  // this page must be in it.
  const { user } = useCurrentUser();
  // The list governs password accounts, so it cannot lock out an admin who
  // signs in through SSO.
  const ownEmailDomain = user?.password_configured
    ? user.email.split("@").pop()?.toLowerCase()
    : undefined;
  const emailDomainsLockYouOut =
    settings?.email_domains_restricted === false &&
    settings.saved_email_domains.length > 0 &&
    ownEmailDomain !== undefined &&
    !settings.saved_email_domains.includes(ownEmailDomain);
  const passwordLockdownLocksOutAdmins =
    settings?.password_auth_enabled === true &&
    signInLocks?.admin_lockout_password_login === true;

  // Invite-only lives in workspace settings, not SecuritySettings, so it has
  // its own save path.
  const workspaceSettings = useSettings();
  const anonymousAccess = usePlaygroundRestriction(
    PlaygroundRestrictedFeature.ANONYMOUS_ACCESS
  );
  const saveWorkspaceSettings = useCallback(
    async (updates: Partial<Settings>) => {
      const newSettings: Settings = {
        ...toSettings(workspaceSettings),
        ...updates,
      };
      try {
        await mutate(
          SWR_KEYS.settings,
          async () => {
            // Send only the changed fields so a stale copy cannot revert
            // another admin's change.
            await updateAdminSettings(updates);
            return newSettings;
          },
          {
            optimisticData: newSettings,
            revalidate: true,
            rollbackOnError: true,
          }
        );
      } catch (err) {
        console.error("Failed to update workspace settings", err);
        const message =
          err instanceof Error && err.message
            ? err.message
            : t("toasts.settingsUpdateFailed");
        toast.error(message);
      }
    },
    [workspaceSettings, t]
  );
  const { data: pinnedFields, error: pinnedFieldsError } = useSWR<string[]>(
    SWR_KEYS.adminSecurityPinnedFields,
    errorHandlingFetcher
  );

  // Local state mirrors the loaded settings. We save on every committed change.
  const [draft, setDraft] = useState<SecuritySettings | null>(null);
  const [domainInput, setDomainInput] = useState("");
  const [lengthEdits, setLengthEdits] = useState<PasswordLengthEdits>({});
  const [rejectedDomains, setRejectedDomains] = useState<string[]>([]);
  // Saves are serialized through a promise chain: overlapping PUTs cannot
  // exist. Only the last queued save adopts the server response, so a
  // mid-queue response never erases a later edit's optimistic state (which
  // full-value fields like the domain list read back at click time).
  // Warns before password login goes off, when that strands users.
  const passwordOffModal = useCreateModal();
  const [checkingStranded, setCheckingStranded] = useState(false);
  const loadPasswordLoginHandoff = useLoadPasswordLoginHandoff();
  const { data: passwordLoginHandoff } = usePasswordLoginHandoff(
    passwordOffModal.isOpen
  );
  const saveQueue = useRef<Promise<void>>(Promise.resolve());
  const savesQueued = useRef(0);

  useEffect(() => {
    // Queued saves own the draft, their optimistic state must survive a cache
    // update landing mid-queue.
    if (settings && savesQueued.current === 0) setDraft(settings);
  }, [settings]);

  const doSave = useCallback(
    async (updates: SecuritySettingsUpdate) => {
      try {
        const response = await fetch(SWR_KEYS.adminSecuritySettings, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          // Send ONLY the changed fields. The backend persists each present key
          // as an explicit override and lets absent keys fall back to env
          // defaults. Sending the full settings would freeze every env default
          // as an override and 403 on operator-locked fields in multi-tenant.
          body: JSON.stringify(updates),
        });
        if (!response.ok) {
          throw new Error(
            await parseErrorDetail(
              response,
              t("toasts.securitySettingsUpdateFailed")
            )
          );
        }
        // PUT returns the new effective settings — adopt them as the source of
        // truth so the UI matches what was actually persisted/merged.
        const effective: SecuritySettings = await response.json();
        if (savesQueued.current === 1) {
          setDraft(effective);
          await mutate(SWR_KEYS.adminSecuritySettings, effective, {
            revalidate: false,
          });
        }
      } catch (error) {
        // Re-sync from the server (the source of truth) rather than a possibly
        // stale local snapshot — a late failure must not clobber other edits
        // that may have succeeded while this request was in flight.
        try {
          if (savesQueued.current === 1) {
            const fresh = await mutate<SecuritySettings>(
              SWR_KEYS.adminSecuritySettings
            );
            // Re-checked after the await: an edit queued during the fetch owns
            // the draft now.
            if (fresh && savesQueued.current === 1) setDraft(fresh);
          }
        } catch {}
        const message =
          error instanceof Error
            ? error.message
            : t("toasts.securitySettingsUpdateFailed");
        toast.error(message);
      }
    },
    [t]
  );

  const saveSettings = useCallback(
    (updates: SecuritySettingsUpdate) => {
      // Applied at enqueue so a full-value edit (the domain list) reads every
      // queued change off `draft`. A null keeps the current value, its env
      // default only arrives with the PUT response.
      setDraft((prev) => {
        if (!prev) return prev;
        const concrete = Object.fromEntries(
          Object.entries(updates).filter(([, value]) => value != null)
        ) as Partial<SecuritySettings>;
        return { ...prev, ...concrete };
      });
      savesQueued.current += 1;
      const run = saveQueue.current
        .then(() => doSave(updates))
        .finally(() => {
          savesQueued.current -= 1;
        });
      // doSave never rejects, the catch keeps the chain alive regardless.
      saveQueue.current = run.catch(() => undefined);
      return run;
    },
    [doSave]
  );

  // The body renders one time, when all of its data is here: a part that
  // waits for pinned fields must not appear after the rest.
  const loadError = settingsError ?? pinnedFieldsError;
  if (!draft || !pinnedFields) {
    return (
      <SettingsLayouts.Root loading error={!!loadError}>
        <SettingsLayouts.Header
          icon={route.icon}
          title={adminRouteTitle(route)}
          description={t("page.description")}
          divider
        />
        <SettingsLayouts.Body />
      </SettingsLayouts.Root>
    );
  }

  // A malformed entry becomes an error tag. It stays on this page and is
  // never saved.
  const domainTags: TagItem[] = [
    ...draft.saved_email_domains.map((domain) => ({
      id: domain,
      label: domain,
      // Without it, the other domains lock out the admin on this page.
      locked: domain === ownEmailDomain && draft.saved_email_domains.length > 1,
    })),
    ...rejectedDomains.map((domain) => ({
      id: domain,
      label: domain,
      error: true,
    })),
  ];

  // The list is written as valid_email_domains and read back as
  // saved_email_domains, so the draft gets the new list here.
  function saveDomains(domains: string[]) {
    setDraft((prev) => prev && { ...prev, saved_email_domains: domains });
    void saveSettings({ valid_email_domains: domains });
  }

  function addDomain() {
    const typed = domainInput.trim().toLowerCase();
    if (typed === "") return;
    const saved = draft?.saved_email_domains ?? [];
    if (!isValidEmailDomain(typed)) {
      if (!rejectedDomains.includes(typed))
        setRejectedDomains([...rejectedDomains, typed]);
    } else if (
      ownEmailDomain !== undefined &&
      typed !== ownEmailDomain &&
      !saved.includes(ownEmailDomain)
    ) {
      // The list would lock out the admin on this page: their own domain
      // goes in first.
      if (!rejectedDomains.includes(typed))
        setRejectedDomains([...rejectedDomains, typed]);
    } else if (!saved.includes(typed)) {
      saveDomains([...saved, typed]);
    }
    setDomainInput("");
  }

  // The SSO switch locks depend on password login.
  async function savePasswordLogin(enabled: boolean): Promise<void> {
    await saveSettings({ password_auth_enabled: enabled });
    await mutateSignInLocks();
  }

  // Turning password login off takes the password from the users who have
  // only that. Each can sign in through SSO only when the identity provider
  // knows the email. The warning shows only when there are such users. A failed check changes
  // nothing.
  async function handlePasswordLoginOff(): Promise<void> {
    if (checkingStranded) return;
    setCheckingStranded(true);
    let strandedUsers: number;
    try {
      const handoff = await loadPasswordLoginHandoff();
      if (!handoff) throw new Error(t("toasts.strandedCheckFailed"));
      strandedUsers = handoff.stranded_user_emails.length;
    } catch {
      toast.error(t("toasts.strandedCheckFailed"));
      return;
    } finally {
      setCheckingStranded(false);
    }
    if (strandedUsers === 0) void savePasswordLogin(false);
    else passwordOffModal.toggle(true);
  }

  function removeDomain(id: string) {
    if (rejectedDomains.includes(id)) {
      setRejectedDomains(rejectedDomains.filter((domain) => domain !== id));
      return;
    }
    const saved = draft?.saved_email_domains ?? [];
    saveDomains(saved.filter((domain) => domain !== id));
  }

  return (
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        icon={route.icon}
        title={adminRouteTitle(route)}
        description={t("page.description")}
        divider
      />

      <passwordOffModal.Provider>
        <ConfirmationModalLayout
          padding={2}
          gap={0}
          icon={SvgAlertTriangle}
          title={t("modals.disablePasswordLogin.title")}
          submit={
            <Button
              variant="danger"
              onClick={() => {
                passwordOffModal.toggle(false);
                void savePasswordLogin(false);
              }}
            >
              {t("modals.disablePasswordLogin.submit.label")}
            </Button>
          }
        >
          {/* The modal opens only after the check loads the users. */}
          {passwordLoginHandoff && (
            <StrandedUsersCard
              emails={passwordLoginHandoff.stranded_user_emails}
              title={t("modals.disablePasswordLogin.stranded.title", {
                count: passwordLoginHandoff.stranded_user_emails.length,
              })}
              description={t(
                "modals.disablePasswordLogin.stranded.description"
              )}
            />
          )}
        </ConfirmationModalLayout>
      </passwordOffModal.Provider>

      <SettingsLayouts.Body>
        <Section gap={3} alignItems="stretch" height="fit">
          <Content
            font="main-content-emphasis"
            title={t("authentication.section.title")}
          />
          {/* Cards of one section are 1rem apart. */}
          <Section gap={4} alignItems="stretch" height="fit">
            <Card border="solid" rounding={4}>
              <Section>
                <ToggleRow
                  title={t("authentication.idpExpiry.title")}
                  description={t("authentication.idpExpiry.description")}
                  checked={draft.track_external_idp_expiry}
                  onCheckedChange={(checked) =>
                    void saveSettings({ track_external_idp_expiry: checked })
                  }
                />

                <ToggleRow
                  title={t("authentication.subjectRelink.title")}
                  description={t("authentication.subjectRelink.description")}
                  checked={draft.allow_same_provider_subject_relink}
                  onCheckedChange={(checked) =>
                    void saveSettings({
                      allow_same_provider_subject_relink: checked,
                    })
                  }
                />

                <ToggleRow
                  title={t("authentication.renamedClaim.title")}
                  description={t("authentication.renamedClaim.description")}
                  checked={draft.allow_renamed_account_claim}
                  onCheckedChange={(checked) =>
                    void saveSettings({ allow_renamed_account_claim: checked })
                  }
                />

                {anonymousAccess.restricted && (
                  <MessageCard
                    icon={SvgLock}
                    title={anonymousAccess.title}
                    description={anonymousAccess.description}
                    rightChildren={
                      anonymousAccess.action && (
                        <SalesActionButton
                          action={anonymousAccess.action}
                          size="sm"
                        />
                      )
                    }
                  />
                )}
                {anonymousAccess.known && (
                  <ToggleRow
                    title={t("authentication.anonymousUsers.title")}
                    description={markdown(
                      t("authentication.anonymousUsers.description")
                    )}
                    checked={
                      !anonymousAccess.restricted &&
                      (workspaceSettings.anonymous_user_enabled ?? false)
                    }
                    onCheckedChange={(checked) =>
                      void saveWorkspaceSettings({
                        anonymous_user_enabled: checked,
                      })
                    }
                    disabled={anonymousAccess.restricted}
                    disabledTooltip={
                      anonymousAccess.restricted
                        ? anonymousAccess.tooltip
                        : undefined
                    }
                  />
                )}

                {!isMultiTenant && (
                  <>
                    {isSingleTenantRuntime && (
                      <ToggleRow
                        title={t("authentication.openSignUp.title")}
                        description={t("authentication.openSignUp.description")}
                        checked={workspaceSettings.invite_only_enabled ?? false}
                        onCheckedChange={(checked) =>
                          void saveWorkspaceSettings({
                            invite_only_enabled: checked,
                          })
                        }
                      />
                    )}

                    {/* The toggle and its field share one zero-gap group, with
                        the space over the field inside the fold, so a closed
                        fold adds no space. */}
                    <Section gap={0} alignItems="stretch" height="fit">
                      <ToggleRow
                        title={t("authentication.emailDomains.title")}
                        description={t(
                          "authentication.emailDomains.description"
                        )}
                        // The list covers sign-up and password sign-in.
                        // With password login off it has no effect, so the
                        // switch shows off. The saved value stays, and
                        // applies again when password login is on.
                        checked={
                          draft.email_domains_restricted &&
                          draft.password_auth_enabled
                        }
                        onCheckedChange={(checked) =>
                          void saveSettings({
                            email_domains_restricted: checked,
                          })
                        }
                        disabled={
                          !draft.password_auth_enabled || emailDomainsLockYouOut
                        }
                        disabledTooltip={
                          draft.password_auth_enabled
                            ? t(
                                "authentication.emailDomains.selfLockoutTooltip"
                              )
                            : t(
                                "authentication.emailDomains.passwordOffTooltip"
                              )
                        }
                      />
                      <Fold
                        open={
                          draft.email_domains_restricted &&
                          draft.password_auth_enabled
                        }
                      >
                        <Section
                          padding={[4, 0, 0, 0]}
                          alignItems="stretch"
                          height="fit"
                        >
                          <InputVertical
                            title={t(
                              "authentication.allowedEmailDomains.title"
                            )}
                            subDescription={t(
                              "authentication.allowedEmailDomains.subDescription"
                            )}
                            // On with no domain restricts nothing, so the page says so.
                            warning={
                              draft.saved_email_domains.length === 0 &&
                              rejectedDomains.length === 0
                                ? t(
                                    "authentication.allowedEmailDomains.emptyWarning"
                                  )
                                : undefined
                            }
                            error={
                              rejectedDomains.some(
                                (domain) => !isValidEmailDomain(domain)
                              )
                                ? t(
                                    "authentication.allowedEmailDomains.invalid"
                                  )
                                : rejectedDomains.length > 0
                                  ? t(
                                      "authentication.emailDomains.selfLockoutTooltip"
                                    )
                                  : undefined
                            }
                            withLabel
                          >
                            <InputTypeInTag
                              tags={domainTags}
                              onRemoveTag={removeDomain}
                              onAdd={addDomain}
                              value={domainInput}
                              onChange={setDomainInput}
                              placeholder={t(
                                "authentication.allowedEmailDomains.placeholder"
                              )}
                            />
                          </InputVertical>
                        </Section>
                      </Fold>
                    </Section>
                  </>
                )}

                {showPasswordLockdown && (
                  <ToggleRow
                    title={t("authentication.passwordLockdown.title")}
                    description={t(
                      "authentication.passwordLockdown.description"
                    )}
                    checked={!draft.password_auth_enabled}
                    onCheckedChange={(checked) => {
                      if (checked) void handlePasswordLoginOff();
                      else void savePasswordLogin(true);
                    }}
                    disabled={
                      pinnedFields.includes("password_auth_enabled") ||
                      passwordLockdownNeedsProvider ||
                      passwordLockdownLocksYouOut ||
                      passwordLockdownLocksOutAdmins
                    }
                    disabledTooltip={
                      pinnedFields.includes("password_auth_enabled")
                        ? t("jwt.pinnedField.description")
                        : passwordLockdownNeedsProvider
                          ? markdown(
                              t(
                                "authentication.passwordLockdown.noProviderTooltip"
                              )
                            )
                          : passwordLockdownLocksYouOut
                            ? markdown(
                                t(
                                  "authentication.passwordLockdown.selfLockoutTooltip"
                                )
                              )
                            : passwordLockdownLocksOutAdmins
                              ? markdown(
                                  t(
                                    "authentication.passwordLockdown.noAdminTooltip"
                                  )
                                )
                              : undefined
                    }
                  />
                )}
              </Section>
            </Card>

            {/* Password policy (single-tenant only). It has no effect while
                password login is off, so the card is disabled then. */}
            {!isMultiTenant && (
              <Disabled
                disabled={!draft.password_auth_enabled}
                tooltip={
                  pinnedFields.includes("password_auth_enabled")
                    ? t("passwordPolicy.pinnedOffTooltip")
                    : t("passwordPolicy.offTooltip")
                }
                tooltipSide="end"
                tooltipAlign="follow"
              >
                <Card border="solid" rounding={4}>
                  <Section>
                    <Content
                      font="main-ui-action"
                      title={t("passwordPolicy.section.title")}
                      description={t("passwordPolicy.section.description")}
                    />

                    <InputColumns>
                      <InputVertical
                        title={t("passwordPolicy.minLength.title")}
                        suffix={t("passwordPolicy.charactersSuffix.label")}
                        withLabel
                      >
                        <InputNumber
                          value={
                            lengthEdits.min !== undefined
                              ? lengthEdits.min
                              : draft.password_min_length
                          }
                          onChange={(min) =>
                            setLengthEdits((edits) => ({ ...edits, min }))
                          }
                          onCommit={(value) => {
                            setLengthEdits(({ max }) => ({ max }));
                            if (
                              value !== null &&
                              value !== draft.password_min_length
                            )
                              void saveSettings({ password_min_length: value });
                          }}
                          allowEmpty={false}
                          min={1}
                          // The minimum cannot go above the maximum.
                          max={draft.password_max_length}
                          placeholder={t(
                            "passwordPolicy.lengthInput.placeholder"
                          )}
                        />
                      </InputVertical>
                      <InputVertical
                        title={t("passwordPolicy.maxLength.title")}
                        suffix={t("passwordPolicy.charactersSuffix.label")}
                        withLabel
                      >
                        <InputNumber
                          value={
                            lengthEdits.max !== undefined
                              ? lengthEdits.max
                              : draft.password_max_length
                          }
                          onChange={(max) =>
                            setLengthEdits((edits) => ({ ...edits, max }))
                          }
                          onCommit={(value) => {
                            setLengthEdits(({ min }) => ({ min }));
                            if (
                              value !== null &&
                              value !== draft.password_max_length
                            )
                              void saveSettings({ password_max_length: value });
                          }}
                          allowEmpty={false}
                          // The maximum cannot go below the minimum.
                          min={Math.max(
                            PASSWORD_MAX_LENGTH_FLOOR,
                            draft.password_min_length
                          )}
                          max={PASSWORD_LENGTH_CAP}
                          placeholder={t(
                            "passwordPolicy.lengthInput.placeholder"
                          )}
                        />
                      </InputVertical>
                    </InputColumns>

                    <ToggleRow
                      title={t("passwordPolicy.requireUppercase.title")}
                      checked={draft.password_require_uppercase}
                      onCheckedChange={(checked) =>
                        void saveSettings({
                          password_require_uppercase: checked,
                        })
                      }
                    />

                    <ToggleRow
                      title={t("passwordPolicy.requireLowercase.title")}
                      checked={draft.password_require_lowercase}
                      onCheckedChange={(checked) =>
                        void saveSettings({
                          password_require_lowercase: checked,
                        })
                      }
                    />

                    <ToggleRow
                      title={t("passwordPolicy.requireNumber.title")}
                      checked={draft.password_require_digit}
                      onCheckedChange={(checked) =>
                        void saveSettings({ password_require_digit: checked })
                      }
                    />

                    <ToggleRow
                      title={t("passwordPolicy.requireSpecialChar.title")}
                      description={markdown(
                        // Kept as an argument: the literal contains `{}`, which ICU
                        // would otherwise parse as a message argument.
                        t("passwordPolicy.requireSpecialChar.description", {
                          characters: SPECIAL_PASSWORD_CHARACTERS,
                        })
                      )}
                      checked={draft.password_require_special_char}
                      onCheckedChange={(checked) =>
                        void saveSettings({
                          password_require_special_char: checked,
                        })
                      }
                    />
                  </Section>
                </Card>
              </Disabled>
            )}

            {/* External JWT auth (single-tenant only). */}
            {!isMultiTenant && (
              <Card border="solid" rounding={4}>
                <Section>
                  <Content
                    font="main-ui-action"
                    title={t("jwt.section.title")}
                    description={t("jwt.section.description")}
                  />

                  <JwtTextRow
                    title={t("jwt.publicKeyUrl.title")}
                    description={t("jwt.publicKeyUrl.description")}
                    value={draft.jwt_public_key_url ?? ""}
                    placeholder={t("placeholders.jwksUrl")}
                    pinned={pinnedFields.includes("jwt_public_key_url")}
                    onCommit={(value) =>
                      saveSettings({ jwt_public_key_url: value || null })
                    }
                  />

                  <JwtTextRow
                    title={t("jwt.expectedAudience.title")}
                    description={t("jwt.expectedAudience.description")}
                    value={draft.jwt_expected_audience ?? ""}
                    placeholder={t("placeholders.audience")}
                    pinned={pinnedFields.includes("jwt_expected_audience")}
                    onCommit={(value) =>
                      saveSettings({ jwt_expected_audience: value || null })
                    }
                  />

                  <JwtTextRow
                    title={t("jwt.expectedIssuer.title")}
                    description={t("jwt.expectedIssuer.description")}
                    value={draft.jwt_expected_issuer ?? ""}
                    placeholder={t("placeholders.issuer")}
                    pinned={pinnedFields.includes("jwt_expected_issuer")}
                    onCommit={(value) =>
                      saveSettings({ jwt_expected_issuer: value || null })
                    }
                  />
                </Section>
              </Card>
            )}
          </Section>
        </Section>

        <Section gap={3} alignItems="stretch" height="fit">
          <Content
            font="main-content-emphasis"
            title={t("adminControls.section.title")}
          />
          {/* Cards of one section are 1rem apart. */}
          <Section gap={4} alignItems="stretch" height="fit">
            <Card border="solid" rounding={4}>
              <Section>
                <InputHorizontal
                  title={t("adminControls.userDirectory.title")}
                  description={t("adminControls.userDirectory.description")}
                  withLabel
                  responsive
                >
                  <div className="w-full sm:w-60">
                    <InputSingleSelect
                      value={
                        draft.user_directory_admin_only
                          ? "admins_only"
                          : "all_users"
                      }
                      onValueChange={(value) =>
                        void saveSettings({
                          user_directory_admin_only: value === "admins_only",
                        })
                      }
                      defaultOption="all_users"
                      placeholder={tInputSelect("placeholder.fallback")}
                      options={[
                        {
                          value: "all_users",
                          title: t(
                            "adminControls.userDirectory.allUsers.label"
                          ),
                          description: t(
                            "adminControls.userDirectory.allUsers.description"
                          ),
                        },
                        {
                          value: "admins_only",
                          title: t(
                            "adminControls.userDirectory.adminsOnly.label"
                          ),
                          description: t(
                            "adminControls.userDirectory.adminsOnly.description"
                          ),
                        },
                      ]}
                    />
                  </div>
                </InputHorizontal>

                <InputHorizontal
                  title={t("adminControls.incognito.title")}
                  description={t("adminControls.incognito.description")}
                  withLabel
                  responsive
                >
                  <div className="w-full sm:w-60">
                    <InputSingleSelect
                      value={draft.incognito_availability}
                      onValueChange={async (value) => {
                        await saveSettings({
                          incognito_availability:
                            value as IncognitoAvailability,
                        });
                        await mutate(SWR_KEYS.incognitoAvailability);
                      }}
                      defaultOption="off"
                      placeholder={tInputSelect("placeholder.fallback")}
                      options={[
                        {
                          value: "off",
                          title: t("adminControls.incognito.off.label"),
                          description: t(
                            "adminControls.incognito.off.description"
                          ),
                        },
                        {
                          value: "everyone",
                          title: t("adminControls.incognito.everyone.label"),
                          description: t(
                            "adminControls.incognito.everyone.description"
                          ),
                        },
                        {
                          value: "groups",
                          title: t("adminControls.incognito.groups.label"),
                          description: t(
                            "adminControls.incognito.groups.description"
                          ),
                        },
                      ]}
                    />
                  </div>
                </InputHorizontal>

                <InputHorizontal
                  title={t("adminControls.incognitoRecords.title")}
                  description={t("adminControls.incognitoRecords.description")}
                  disabled={draft.incognito_availability === "off"}
                  disabledTooltip={
                    draft.incognito_availability === "off"
                      ? t("adminControls.incognitoRecords.offTooltip")
                      : undefined
                  }
                  withLabel
                  responsive
                >
                  <div className="w-full sm:w-60">
                    <InputSingleSelect
                      value={draft.incognito_record_mode}
                      onValueChange={(value) =>
                        void saveSettings({
                          incognito_record_mode: value as IncognitoRecordMode,
                        })
                      }
                      defaultOption="usage_only"
                      placeholder={tInputSelect("placeholder.fallback")}
                      options={[
                        {
                          value: "usage_only",
                          title: t(
                            "adminControls.incognitoRecords.usageOnly.label"
                          ),
                          description: t(
                            "adminControls.incognitoRecords.usageOnly.description"
                          ),
                        },
                        {
                          value: "full_history",
                          title: t(
                            "adminControls.incognitoRecords.fullHistory.label"
                          ),
                          description: t(
                            "adminControls.incognitoRecords.fullHistory.description"
                          ),
                        },
                      ]}
                    />
                  </div>
                </InputHorizontal>

                <InputHorizontal
                  title={t("adminControls.queryHistory.title")}
                  description={t("adminControls.queryHistory.description")}
                  withLabel
                  responsive
                >
                  <div className="w-full sm:w-60">
                    <InputSingleSelect
                      value={
                        workspaceSettings.query_history_type ??
                        QueryHistoryType.NORMAL
                      }
                      onValueChange={(value) =>
                        void saveWorkspaceSettings({
                          // SAFETY: the options only hold QueryHistoryType values.
                          query_history_type: value as QueryHistoryType,
                        })
                      }
                      defaultOption={QueryHistoryType.NORMAL}
                      placeholder={tInputSelect("placeholder.fallback")}
                      options={[
                        {
                          value: QueryHistoryType.NORMAL,
                          title: t("adminControls.queryHistory.normal.label"),
                          description: t(
                            "adminControls.queryHistory.normal.description"
                          ),
                        },
                        {
                          value: QueryHistoryType.ANONYMIZED,
                          title: t(
                            "adminControls.queryHistory.anonymized.label"
                          ),
                          description: t(
                            "adminControls.queryHistory.anonymized.description"
                          ),
                        },
                        {
                          value: QueryHistoryType.DISABLED,
                          title: t("adminControls.queryHistory.disabled.label"),
                          description: t(
                            "adminControls.queryHistory.disabled.description"
                          ),
                        },
                      ]}
                    />
                  </div>
                </InputHorizontal>

                {/* Below Enterprise only the dropdown is locked. */}
                <InputHorizontal
                  title={t("adminControls.retention.title")}
                  description={t("adminControls.retention.description", {
                    appName: workspaceSettings.appName,
                  })}
                  tag={!enterpriseTier ? plans[Tier.ENTERPRISE].tag : undefined}
                  withLabel
                  responsive
                >
                  <div className="w-full sm:w-60">
                    <RetentionField
                      value={
                        workspaceSettings.maximum_chat_retention_days ?? null
                      }
                      onSave={(maximum_chat_retention_days) =>
                        void saveWorkspaceSettings({
                          maximum_chat_retention_days,
                        })
                      }
                    />
                  </div>
                </InputHorizontal>

                {!isMultiTenant && (
                  <InputHorizontal
                    title={t("adminControls.maskCredentials.title")}
                    description={t("adminControls.maskCredentials.description")}
                    withLabel
                    responsive
                  >
                    <div className="w-full sm:w-60">
                      <InputSingleSelect
                        value={
                          draft.mask_credential_prefix ? "masked" : "visible"
                        }
                        onValueChange={(value) =>
                          void saveSettings({
                            mask_credential_prefix: value === "masked",
                          })
                        }
                        defaultOption="masked"
                        placeholder={tInputSelect("placeholder.fallback")}
                        options={[
                          {
                            value: "masked",
                            title: t(
                              "adminControls.maskCredentials.masked.label"
                            ),
                            description: t(
                              "adminControls.maskCredentials.masked.description"
                            ),
                          },
                          {
                            value: "visible",
                            title: t(
                              "adminControls.maskCredentials.visible.label"
                            ),
                            description: t(
                              "adminControls.maskCredentials.visible.description"
                            ),
                          },
                        ]}
                      />
                    </div>
                  </InputHorizontal>
                )}

                {enterpriseTier && (
                  <ToggleRow
                    title={t("adminControls.connectorGroupRestrictions.title")}
                    description={t(
                      "adminControls.connectorGroupRestrictions.description"
                    )}
                    checked={draft.allow_connector_group_restrictions}
                    onCheckedChange={(checked) =>
                      void saveSettings({
                        allow_connector_group_restrictions: checked,
                      })
                    }
                  />
                )}
              </Section>
            </Card>
          </Section>
        </Section>

        {/* On Onyx Cloud the operator sets all of this, so there is nothing
            to show. */}
        {!isMultiTenant && (
          <Section gap={3} alignItems="stretch" height="fit">
            <Content
              font="main-content-emphasis"
              title={t("networkSafety.section.title")}
            />
            {/* Cards of one section are 1rem apart. */}
            <Section gap={4} alignItems="stretch" height="fit">
              <Card border="solid" rounding={4}>
                <Section>
                  <ToggleRow
                    title={t("networkSafety.envInjection.title")}
                    description={t("networkSafety.envInjection.description")}
                    checked={draft.llm_custom_config_env_injection}
                    onCheckedChange={(checked) =>
                      void saveSettings({
                        llm_custom_config_env_injection: checked,
                      })
                    }
                  />

                  <InputHorizontal
                    title={t("networkSafety.ssrf.title")}
                    description={t("networkSafety.ssrf.description")}
                    withLabel
                    responsive
                  >
                    <div className="w-full sm:w-60">
                      <InputSingleSelect
                        value={draft.ssrf_protection_level}
                        onValueChange={(value) =>
                          void saveSettings({
                            ssrf_protection_level: value as SSRFProtectionLevel,
                          })
                        }
                        defaultOption="validate_all"
                        placeholder={tInputSelect("placeholder.fallback")}
                        options={[
                          {
                            value: "validate_all",
                            title: t("networkSafety.ssrf.validateAll.label"),
                            description: t(
                              "networkSafety.ssrf.validateAll.description"
                            ),
                          },
                          {
                            value: "validate_llm",
                            title: t("networkSafety.ssrf.validateLlm.label"),
                            description: t(
                              "networkSafety.ssrf.validateLlm.description"
                            ),
                          },
                          {
                            value: "allow_private_network",
                            title: t(
                              "networkSafety.ssrf.allowPrivateNetwork.label"
                            ),
                            description: t(
                              "networkSafety.ssrf.allowPrivateNetwork.description"
                            ),
                          },
                          {
                            value: "disabled",
                            title: t("networkSafety.ssrf.disabled.label"),
                            description: t(
                              "networkSafety.ssrf.disabled.description"
                            ),
                          },
                        ]}
                      />
                    </div>
                  </InputHorizontal>
                </Section>
              </Card>
            </Section>
          </Section>
        )}

        {!isMultiTenant && isSingleTenantRuntime && (
          <AuditLogsSection
            categories={draft.audit_event_categories}
            includeQueryText={draft.audit_include_query_text}
            onSave={(updates) => void saveSettings(updates)}
          />
        )}
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
