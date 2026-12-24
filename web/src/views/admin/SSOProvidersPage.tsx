"use client";

import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useDeferredValue, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  CopyButton,
  FoldButton,
  MessageCard,
  InputSwitch,
  SelectCard,
  ShadowDiv,
  Tag,
  Text,
  useCreateModal,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import { useSearchableGrid } from "@opal/hooks";
import { GridSearchInput, SearchableListBody } from "@/lib/common/components";
import {
  SvgAlertTriangle,
  SvgPlus,
  SvgPlay,
  SvgSettings,
  SvgTrash,
  SvgUser,
} from "@opal/icons";
import {
  ConfirmationModalLayout,
  ContentAction,
  InputPadder,
  Section,
  SettingsLayouts,
  toast,
} from "@opal/layouts";
import { escapeMarkdown, markdown, richNodes } from "@opal/utils";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { FetchError } from "@/lib/fetcher";
import { useSettings } from "@/lib/settings/hooks";
import { Tier } from "@/lib/tiers/types";
import { handOffSignIn, handsOffSignIn } from "@/lib/oauth/launch";
import type { SSOProviderResponse } from "@/lib/sso/types";
import { tierAtLeast } from "@/lib/tiers/utils";
import {
  useLoadSSOProviderHandoff,
  useSSOProviderHandoff,
  useSSOProviderEnabledLock,
  useSSOProviders,
} from "@/lib/sso/hooks";
import {
  deleteSSOProvider,
  setSSOProviderEnabled,
  startSSOProviderSignInTest,
} from "@/lib/sso/svc";
import { SSO_PROVIDER_DETAILS } from "@/lib/sso/utils";
import { SSOProviderModal } from "@/sections/modals/sso/SSOProviderModal";

const route = ADMIN_ROUTES.SSO_PROVIDERS;

interface ShellProps {
  children: React.ReactNode;
  /** The search field, under the title. */
  search?: React.ReactNode;
  onAddProvider: () => void;
  addGated?: boolean;
  loading?: boolean;
  /** Why the providers did not load. The body then shows the error state. */
  error?: string | false;
}

function Shell({
  children,
  search,
  onAddProvider,
  addGated,
  loading,
  error = false,
}: ShellProps) {
  const t = useTranslations("admin.ssoProviders");
  const adminRouteTitle = useAdminRouteTitle();

  return (
    <SettingsLayouts.Root loading={loading} error={error}>
      <SettingsLayouts.Header
        icon={route.icon}
        title={adminRouteTitle(route)}
        description={t("page.description")}
        actions={[
          <Button
            key="primary"
            icon={SvgPlus}
            onClick={onAddProvider}
            // Disabled until the providers load: the gate is not known.
            disabled={loading || !!error || addGated}
            tooltip={addGated ? t("addProvider.gatedTooltip") : undefined}
          >
            {t("addProvider.button.label")}
          </Button>,
        ]}
      >
        {search}
      </SettingsLayouts.Header>
      <SettingsLayouts.Body>{children}</SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}

interface SSOProviderCardProps {
  provider: SSOProviderResponse;
}

interface SSOProviderUsersProps {
  provider: SSOProviderResponse;
}

/**
 * The users a provider strands when it is turned off, for the confirmation's
 * body: it is their only enabled provider, so they cannot sign in.
 * Rendered only while its modal is open, so it fetches on open.
 */
function SSOProviderStrandedUsers({ provider }: SSOProviderUsersProps) {
  const t = useTranslations("admin.ssoProviders.modals.disableProvider");
  const { data: handoff } = useSSOProviderHandoff(provider.id);
  const [open, setOpen] = useState(false);

  // The modal opens only after the check loads the users.
  if (!handoff) return null;
  if (handoff.stranded_user_emails.length === 0) {
    return (
      <InputPadder>
        <Text as="p" color="text-03">
          {t("noneStranded")}
        </Text>
      </InputPadder>
    );
  }
  const foldLabel = t(open ? "stranded.hide" : "stranded.show");
  return (
    <MessageCard
      outerPadding={1}
      innerPadding={1}
      variant="warning"
      title={t("stranded.title", {
        count: handoff.stranded_user_emails.length,
      })}
      description={t("stranded.description")}
      rightChildren={
        <FoldButton
          open={open}
          size="md"
          tooltip={foldLabel}
          aria-label={foldLabel}
          onClick={() => setOpen((current) => !current)}
        />
      }
      // Folded by default: the users show when the admin asks for them.
      bottomChildren={
        open ? (
          <ShadowDiv variant="mask" className="max-h-40">
            <Section
              flexDirection="row"
              justifyContent="start"
              alignItems="start"
              height="fit"
              gap={1}
              padding={1}
              wrap
            >
              {handoff.stranded_user_emails.map((email) => (
                <Tag key={email} icon={SvgUser} title={email} truncate />
              ))}
            </Section>
          </ShadowDiv>
        ) : undefined
      }
    />
  );
}

/** One provider: its switch, its settings modal and its confirmations. */
function SSOProviderCard({ provider }: SSOProviderCardProps) {
  const t = useTranslations("admin.ssoProviders");
  const { mutate } = useSSOProviders();
  const editModal = useCreateModal();
  const deleteModal = useCreateModal();
  // Warns before the switch turns the provider off.
  const disableModal = useCreateModal();
  // The switch shows the value being saved at once, and goes back if the
  // save fails. `null` when no save runs.
  const [savingEnabled, setSavingEnabled] = useState<boolean | null>(null);
  const [deleting, setDeleting] = useState(false);
  // The check for stranded users that runs before the provider goes off.
  const [checkingStranded, setCheckingStranded] = useState(false);
  const loadHandoff = useLoadSSOProviderHandoff();
  const isPending = savingEnabled !== null || deleting || checkingStranded;
  // Fetched only while the delete confirmation is open. A delete does not
  // wait for it: it only adds the note about renamed users.
  const { data: handoff } = useSSOProviderHandoff(
    deleteModal.isOpen ? provider.id : null
  );
  const renamedUsers = handoff?.renamed_users ?? 0;
  const enabledLock = useSSOProviderEnabledLock(provider);
  const lockTooltips = {
    lastSignIn: markdown(t("lastSignInTooltip")),
    tier: t("addProvider.gatedTooltip"),
  };
  // The card keeps its hover look while one of its modals is open.
  const modalOpen =
    editModal.isOpen || deleteModal.isOpen || disableModal.isOpen;

  function showError(error: unknown) {
    toast.error(
      error instanceof Error ? error.message : t("toasts.unexpectedError")
    );
  }

  async function handleEnabledChange(enabled: boolean): Promise<void> {
    // A flip made while a save runs is ignored: two enable writes must not
    // land out of order.
    if (isPending) return;
    await saveEnabled(enabled);
  }

  async function saveEnabled(enabled: boolean): Promise<void> {
    setSavingEnabled(enabled);
    try {
      await setSSOProviderEnabled(provider.id, enabled);
      await mutate();
    } catch (error) {
      showError(error);
    } finally {
      setSavingEnabled(null);
    }
  }

  // Turning off strands the users who have no other provider. The warning
  // shows only when there are such users. A failed check changes nothing.
  async function handleTurnOff(): Promise<void> {
    if (isPending) return;
    setCheckingStranded(true);
    let strandedUsers: number;
    try {
      const handoff = await loadHandoff(provider.id);
      if (!handoff) throw new Error(t("toasts.strandedCheckFailed"));
      strandedUsers = handoff.stranded_user_emails.length;
    } catch {
      toast.error(t("toasts.strandedCheckFailed"));
      return;
    } finally {
      setCheckingStranded(false);
    }
    if (strandedUsers === 0) await saveEnabled(false);
    else disableModal.toggle(true);
  }

  // The popup opens in the click, before the request: a browser blocks a
  // window that opens after an await.
  async function handleSignInTest(): Promise<void> {
    // The desktop app opens a provider's page in the system browser.
    if (handsOffSignIn()) {
      try {
        const authorizationUrl = await startSSOProviderSignInTest(provider.id);
        if (!handOffSignIn(authorizationUrl)) {
          throw new Error(t("toasts.unexpectedError"));
        }
      } catch (error) {
        showError(error);
      }
      return;
    }
    const popup = window.open(
      "about:blank",
      "sso-sign-in-test",
      "popup,width=520,height=720"
    );
    if (!popup) {
      toast.error(t("toasts.popupBlocked"));
      return;
    }
    // The provider's page must not get a handle on this admin page.
    popup.opener = null;
    try {
      const url = new URL(await startSSOProviderSignInTest(provider.id));
      // The URL comes from the provider's settings. Another scheme, such as
      // javascript:, would run in this origin.
      if (url.protocol !== "https:" && url.protocol !== "http:") {
        throw new Error(t("toasts.unexpectedError"));
      }
      popup.location.href = url.href;
    } catch (error) {
      popup.close();
      showError(error);
    }
  }

  async function handleDelete(): Promise<void> {
    setDeleting(true);
    try {
      await deleteSSOProvider(provider.id);
      await mutate();
      deleteModal.toggle(false);
    } catch (error) {
      showError(error);
    } finally {
      setDeleting(false);
    }
  }

  return (
    <>
      <editModal.Provider>
        <SSOProviderModal
          provider={provider}
          onSaved={async () => {
            await mutate();
          }}
        />
      </editModal.Provider>

      <deleteModal.Provider>
        <ConfirmationModalLayout
          padding={2}
          gap={0}
          icon={SvgTrash}
          title={markdown(
            t("modals.deleteProvider.title", {
              name: escapeMarkdown(provider.display_name),
            })
          )}
          submit={
            <Button
              variant="danger"
              disabled={deleting}
              onClick={() => {
                void handleDelete();
              }}
            >
              {t("modals.deleteProvider.submit.label")}
            </Button>
          }
        >
          <InputPadder>
            <Section gap={2} alignItems="stretch" height="fit">
              <Text as="p" color="text-03">
                {t("modals.deleteProvider.description")}
              </Text>
              {renamedUsers > 0 && (
                <Text as="p" color="text-03">
                  {markdown(
                    t("modals.deleteProvider.renamedUsers", {
                      count: renamedUsers,
                    })
                  )}
                </Text>
              )}
            </Section>
          </InputPadder>
        </ConfirmationModalLayout>
      </deleteModal.Provider>

      <disableModal.Provider>
        <ConfirmationModalLayout
          padding={2}
          gap={0}
          icon={SvgAlertTriangle}
          title={markdown(
            t("modals.disableProvider.title", {
              name: escapeMarkdown(provider.display_name),
            })
          )}
          submit={
            <Button
              variant="danger"
              onClick={() => {
                disableModal.toggle(false);
                void handleEnabledChange(false);
              }}
            >
              {t("modals.disableProvider.submit.label")}
            </Button>
          }
        >
          <SSOProviderStrandedUsers provider={provider} />
        </ConfirmationModalLayout>
      </disableModal.Provider>

      <Hoverable.Root
        group="SSOProviderCard"
        interaction={modalOpen ? "hover" : "rest"}
      >
        <SelectCard
          state="filled"
          interaction={modalOpen ? "hover" : undefined}
          padding={2}
          rounding={4}
          aria-label={provider.display_name}
          // Lets the search field find the first card to focus.
          data-sso-provider-card=""
          onClick={() => editModal.toggle(true)}
        >
          <ContentAction
            font="main-ui-action"
            icon={SSO_PROVIDER_DETAILS[provider.provider_type].icon}
            title={provider.display_name}
            suffix={SSO_PROVIDER_DETAILS[provider.provider_type].label}
            // The copy button is beside the URI that it copies.
            description={richNodes(
              <Section
                flexDirection="row"
                justifyContent="start"
                width="fit"
                height="fit"
                gap={1}
              >
                <Text font="secondary-body" color="inherit" maxLines={1}>
                  {provider.redirect_uri}
                </Text>
                <CopyButton
                  size="xs"
                  tooltip={t("copyRedirectUri.tooltip")}
                  disabled={isPending}
                  getCopyText={() => provider.redirect_uri}
                />
              </Section>
            )}
            titleMaxLines={1}
            padding={2}
            rightChildren={
              <Section width="fit" height="fit" alignItems="end" gap={0}>
                <Section
                  // In line with the title, 0.5rem inside the card.
                  flexDirection="row"
                  width="fit"
                  height="fit"
                  padding={2}
                >
                  <InputSwitch
                    checked={savingEnabled ?? provider.enabled}
                    loading={savingEnabled !== null || checkingStranded}
                    disabled={enabledLock !== null}
                    tooltip={
                      enabledLock ? lockTooltips[enabledLock] : undefined
                    }
                    onClick={(event) => event.stopPropagation()}
                    onCheckedChange={(enabled) => {
                      // Turning off needs a confirmation: users lose this
                      // way to sign in.
                      if (enabled) void handleEnabledChange(true);
                      else void handleTurnOff();
                    }}
                  />
                </Section>
                <Section
                  flexDirection="row"
                  justifyContent="end"
                  width="fit"
                  height="fit"
                  gap={0}
                >
                  <Hoverable.Item
                    group="SSOProviderCard"
                    variant="appear-on-hover"
                  >
                    <Button
                      icon={SvgTrash}
                      prominence="tertiary"
                      // An enabled provider cannot be deleted: turn it off
                      // first.
                      tooltip={
                        provider.enabled
                          ? t("deleteProvider.enabledTooltip")
                          : t("deleteProvider.tooltip")
                      }
                      disabled={isPending || provider.enabled}
                      onClick={(event) => {
                        event.stopPropagation();
                        deleteModal.toggle(true);
                      }}
                    />
                  </Hoverable.Item>
                  {/* SAML sign-in has its own flow, with no test. */}
                  {provider.provider_type !== "SAML" && (
                    <Hoverable.Item
                      group="SSOProviderCard"
                      variant="appear-on-hover"
                    >
                      <Button
                        icon={SvgPlay}
                        prominence="tertiary"
                        tooltip={
                          provider.enabled
                            ? t("testProvider.tooltip")
                            : t("testProvider.disabledTooltip")
                        }
                        disabled={isPending || !provider.enabled}
                        onClick={(event) => {
                          event.stopPropagation();
                          void handleSignInTest();
                        }}
                      />
                    </Hoverable.Item>
                  )}
                  <Button
                    icon={SvgSettings}
                    prominence="tertiary"
                    // Does what a click on the card does, so the card is the
                    // tab stop.
                    tabIndex={-1}
                    tooltip={t("editProvider.tooltip")}
                    disabled={isPending}
                    onClick={(event) => {
                      event.stopPropagation();
                      editModal.toggle(true);
                    }}
                  />
                </Section>
              </Section>
            }
          />
        </SelectCard>
      </Hoverable.Root>
    </>
  );
}

export default function SSOProvidersPage() {
  const t = useTranslations("admin.ssoProviders");
  const createModal = useCreateModal();
  const settings = useSettings();
  const { data: providers, error, isLoading, mutate } = useSSOProviders();

  // Mirrors the backend gate: below Enterprise, adding is blocked only while
  // another provider is enabled (new providers are created enabled).
  const addGated =
    !tierAtLeast(settings?.tier, Tier.ENTERPRISE) &&
    Boolean(providers?.some((provider) => provider.enabled));

  const [rawQuery, setQuery] = useState("");
  const query = useDeferredValue(rawQuery).trim().toLowerCase();
  const search = useSearchableGrid({
    query: rawQuery,
    setQuery,
    itemSelector: "[data-sso-provider-card]",
  });
  const { gridRef } = search;
  // A provider matches on its names, its type, its redirect URI or one of its
  // email domains.
  const visibleProviders = (providers ?? []).filter((provider) =>
    [
      provider.display_name,
      provider.name,
      SSO_PROVIDER_DETAILS[provider.provider_type].label,
      provider.redirect_uri,
      ...provider.allowed_email_domains,
    ].some((text) => text.toLowerCase().includes(query))
  );

  function openCreateModal() {
    createModal.toggle(true);
  }

  // The backend's reason where it gives one.
  const errorDetail =
    error instanceof FetchError && typeof error.info?.detail === "string"
      ? error.info.detail
      : t("loadError.description");

  return (
    <>
      <Shell
        onAddProvider={openCreateModal}
        addGated={addGated}
        loading={isLoading}
        error={error ? errorDetail : false}
        search={
          <GridSearchInput
            search={search}
            value={rawQuery}
            onChange={setQuery}
            item={t("search.item")}
          />
        }
      >
        <SearchableListBody
          query={rawQuery}
          hasMatches={visibleProviders.length > 0}
          item={t("search.item")}
          emptyDescription={t("empty.description")}
        >
          <Section ref={gridRef} gap={2} alignItems="stretch" height="fit">
            {visibleProviders.map((provider) => (
              <SSOProviderCard key={provider.id} provider={provider} />
            ))}
          </Section>
        </SearchableListBody>
      </Shell>

      <createModal.Provider>
        <SSOProviderModal
          provider={null}
          onSaved={async () => {
            await mutate();
          }}
        />
      </createModal.Provider>
    </>
  );
}
