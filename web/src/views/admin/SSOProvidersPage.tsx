"use client";

import type { SsoProviderHandoffResponse } from "@onyx-ai/shared/api";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useDeferredValue, useState } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import {
  Button,
  CopyButton,
  MessageCard,
  InputSwitch,
  SelectCard,
  Text,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import { useSearchableGrid } from "@opal/hooks";
import { GridSearchInput, NoResults } from "@/lib/common/components";
import { SvgPlus, SvgSettings, SvgTrash } from "@opal/icons";
import SvgNoResult from "@opal/illustrations/no-result";
import {
  ConfirmationModalLayout,
  ContentAction,
  IllustrationContent,
  Section,
  SettingsLayouts,
  toast,
} from "@opal/layouts";
import { escapeMarkdown, markdown, richNodes } from "@opal/utils";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { useSettings } from "@/lib/settings/hooks";
import { Tier } from "@/lib/tiers/types";
import type { SSOProviderResponse } from "@/lib/sso/types";
import { tierAtLeast } from "@/lib/tiers/utils";
import { deleteSSOProvider, setSSOProviderEnabled } from "@/lib/sso/svc";
import { SSO_PROVIDER_DETAILS } from "@/lib/sso/utils";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useCreateModal } from "@opal/components";
import { SSOProviderModal } from "@/sections/modals/sso/SSOProviderModal";

const route = ADMIN_ROUTES.SSO_PROVIDERS;

interface ShellProps {
  children: React.ReactNode;
  /** The search field, under the title. */
  search?: React.ReactNode;
  onAddProvider: () => void;
  addGated?: boolean;
  loading?: boolean;
}

function Shell({
  children,
  search,
  onAddProvider,
  addGated,
  loading,
}: ShellProps) {
  const t = useTranslations("admin.ssoProviders");
  const adminRouteTitle = useAdminRouteTitle();

  return (
    <SettingsLayouts.Root loading={loading}>
      <SettingsLayouts.Header
        icon={route.icon}
        title={adminRouteTitle(route)}
        description={t("page.description")}
        actions={[
          <Button
            key="primary"
            icon={SvgPlus}
            onClick={onAddProvider}
            disabled={addGated}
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

export default function SSOProvidersPage() {
  const t = useTranslations("admin.ssoProviders");
  const [editProvider, setEditProvider] = useState<SSOProviderResponse | null>(
    null
  );
  // Saves for different providers can overlap; each keeps its own spinner.
  const [pendingProviderIds, setPendingProviderIds] = useState<
    ReadonlySet<number>
  >(() => new Set());

  function markPending(providerId: number, pending: boolean) {
    setPendingProviderIds((current) => {
      const next = new Set(current);
      if (pending) next.add(providerId);
      else next.delete(providerId);
      return next;
    });
  }
  // The switch shows the value being saved at once, and goes back if the
  // save fails.
  const [savingEnabled, setSavingEnabled] = useState<
    ReadonlyMap<number, boolean>
  >(() => new Map());

  function markSavingEnabled(providerId: number, enabled: boolean | null) {
    setSavingEnabled((current) => {
      const next = new Map(current);
      if (enabled === null) next.delete(providerId);
      else next.set(providerId, enabled);
      return next;
    });
  }
  const [deleteTarget, setDeleteTarget] = useState<SSOProviderResponse | null>(
    null
  );
  const setupModal = useCreateModal();
  const deleteModal = useCreateModal();
  const settings = useSettings();
  const {
    data: providers,
    error,
    isLoading,
    mutate,
  } = useSWR<SSOProviderResponse[]>(
    SWR_KEYS.adminSsoProviders,
    errorHandlingFetcher
  );
  // Counts for the delete confirmation, fetched only while a target is picked.
  const {
    data: handoff,
    error: handoffError,
    isLoading: handoffLoading,
  } = useSWR<SsoProviderHandoffResponse>(
    deleteTarget ? SWR_KEYS.adminSsoProviderHandoff(deleteTarget.id) : null,
    errorHandlingFetcher
  );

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
    setEditProvider(null);
    setupModal.toggle(true);
  }

  function openEditModal(provider: SSOProviderResponse) {
    setEditProvider(provider);
    setupModal.toggle(true);
  }

  async function handleEnabledChange(
    provider: SSOProviderResponse,
    enabled: boolean
  ): Promise<void> {
    markPending(provider.id, true);
    markSavingEnabled(provider.id, enabled);

    try {
      await setSSOProviderEnabled(provider.id, enabled);
      await mutate();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("toasts.unexpectedError")
      );
    } finally {
      markPending(provider.id, false);
      markSavingEnabled(provider.id, null);
    }
  }

  function openDeleteModal(provider: SSOProviderResponse) {
    setDeleteTarget(provider);
    deleteModal.toggle(true);
  }

  async function handleDelete(provider: SSOProviderResponse): Promise<void> {
    markPending(provider.id, true);

    try {
      await deleteSSOProvider(provider.id);
      await mutate();
      deleteModal.toggle(false);
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("toasts.unexpectedError")
      );
    } finally {
      markPending(provider.id, false);
    }
  }

  if (error) {
    const detail =
      error instanceof FetchError && typeof error.info?.detail === "string"
        ? error.info.detail
        : error.message;

    return (
      <Shell onAddProvider={openCreateModal} addGated={addGated}>
        <MessageCard
          variant="error"
          title={t("loadError.title")}
          description={detail ?? t("loadError.description")}
        />
      </Shell>
    );
  }

  return (
    <>
      <Shell
        onAddProvider={openCreateModal}
        addGated={addGated}
        loading={isLoading}
        search={
          <GridSearchInput
            search={search}
            value={rawQuery}
            onChange={setQuery}
            item={t("search.item")}
          />
        }
      >
        {visibleProviders.length === 0 && rawQuery !== "" ? (
          <NoResults item={t("search.item")} />
        ) : !providers?.length ? (
          <IllustrationContent
            illustration={SvgNoResult}
            title={t("empty.title")}
            description={t("empty.description")}
          />
        ) : (
          <Section ref={gridRef} gap={2} alignItems="stretch" height="fit">
            {visibleProviders.map((provider) => {
              const isPending = pendingProviderIds.has(provider.id);
              // The card keeps its hover look while one of its modals is open.
              const modalOpen =
                (setupModal.isOpen && editProvider?.id === provider.id) ||
                (deleteModal.isOpen && deleteTarget?.id === provider.id);

              return (
                <Hoverable.Root
                  key={provider.id}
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
                    onClick={(event) => {
                      // The controls inside the card do their own work.
                      if (
                        event.target instanceof Element &&
                        event.target.closest("[data-sso-card-actions]")
                      )
                        return;
                      openEditModal(provider);
                    }}
                  >
                    <ContentAction
                      font="main-ui-action"
                      icon={SSO_PROVIDER_DETAILS[provider.provider_type].icon}
                      title={provider.display_name}
                      suffix={
                        SSO_PROVIDER_DETAILS[provider.provider_type].label
                      }
                      // The copy button is beside the URI that it copies.
                      description={richNodes(
                        <Section
                          data-sso-card-actions=""
                          flexDirection="row"
                          justifyContent="start"
                          width="fit"
                          height="fit"
                          gap={1}
                        >
                          <Text
                            font="secondary-body"
                            color="inherit"
                            maxLines={1}
                          >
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
                        <Section
                          data-sso-card-actions=""
                          width="fit"
                          height="fit"
                          alignItems="end"
                          gap={0}
                        >
                          <Section
                            // In line with the title, 0.5rem inside the card.
                            flexDirection="row"
                            width="fit"
                            height="fit"
                            padding={2}
                          >
                            <InputSwitch
                              checked={
                                savingEnabled.get(provider.id) ??
                                provider.enabled
                              }
                              // A spinner while this provider saves. A flip made
                              // meanwhile is ignored: two enable writes must not
                              // land out of order.
                              loading={isPending}
                              onCheckedChange={(enabled) => {
                                if (isPending) return;
                                void handleEnabledChange(provider, enabled);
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
                                tooltip={t("deleteProvider.tooltip")}
                                disabled={isPending}
                                onClick={() => openDeleteModal(provider)}
                              />
                            </Hoverable.Item>
                            <Button
                              icon={SvgSettings}
                              prominence="tertiary"
                              // Does what a click on the card does, so the card
                              // is the tab stop.
                              tabIndex={-1}
                              tooltip={t("editProvider.tooltip")}
                              disabled={isPending}
                              onClick={() => openEditModal(provider)}
                            />
                          </Section>
                        </Section>
                      }
                    />
                  </SelectCard>
                </Hoverable.Root>
              );
            })}
          </Section>
        )}
      </Shell>

      <setupModal.Provider>
        <SSOProviderModal
          provider={editProvider}
          onSaved={async () => {
            await mutate();
          }}
        />
      </setupModal.Provider>

      {deleteTarget && (
        <deleteModal.Provider>
          <ConfirmationModalLayout
            icon={SvgTrash}
            title={markdown(
              t("modals.deleteProvider.title", {
                name: escapeMarkdown(deleteTarget.display_name),
              })
            )}
            submit={
              <Button
                variant="danger"
                disabled={pendingProviderIds.has(deleteTarget.id) || !handoff}
                tooltip={
                  handoff
                    ? undefined
                    : handoffError
                      ? t("modals.deleteProvider.countsError")
                      : t("modals.deleteProvider.countsLoading")
                }
                onClick={() => {
                  void handleDelete(deleteTarget);
                }}
              >
                {t("modals.deleteProvider.submit.label")}
              </Button>
            }
          >
            <Section gap={2} alignItems="start">
              <Text as="p" color="text-03">
                {t("modals.deleteProvider.description", {
                  name: deleteTarget.display_name,
                })}
              </Text>
              {handoffLoading && (
                <Text as="p" color="text-03">
                  {t("modals.deleteProvider.countsLoading")}
                </Text>
              )}
              {handoffError && (
                <Text as="p" color="text-03">
                  {t("modals.deleteProvider.countsError")}
                </Text>
              )}
              {handoff && (
                <Text as="p" color="text-03">
                  {t("modals.deleteProvider.linkedUsers", {
                    count: handoff.linked_users,
                    name: deleteTarget.display_name,
                  })}
                </Text>
              )}
              {handoff && handoff.renamed_users > 0 && (
                <Text as="p" color="text-03">
                  {t("modals.deleteProvider.renamedUsers", {
                    count: handoff.renamed_users,
                  })}
                </Text>
              )}
            </Section>
          </ConfirmationModalLayout>
        </deleteModal.Provider>
      )}
    </>
  );
}
