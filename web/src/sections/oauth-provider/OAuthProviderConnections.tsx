"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR from "swr";
import type { OAuthProviderGrantInfo } from "@onyx-ai/shared/api";
import { Button, Card, Text, useCreateModal } from "@opal/components";
import { SvgUnplug } from "@opal/icons";
import {
  ConfirmationModalLayout,
  Content,
  Section,
  toast,
} from "@opal/layouts";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { useSettings } from "@/lib/settings/hooks";
import { useUser } from "@/providers/UserProvider";
import { SWR_KEYS } from "@/lib/swr-keys";

export default function OAuthProviderConnections() {
  const t = useTranslations("mcpOAuth");
  const format = useFormatter();
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const enabled = useSettings().oauth_provider_enabled;
  const { user } = useUser();
  const [selected, setSelected] = useState<OAuthProviderGrantInfo | null>(null);
  const disconnectModal = useCreateModal();
  const [revoking, setRevoking] = useState(false);
  const { data, error, isLoading, mutate } = useSWR<
    OAuthProviderGrantInfo[],
    FetchError
  >(
    enabled && user ? [SWR_KEYS.oauthProviderGrants, user.id] : null,
    ([url]: [string, string]) =>
      errorHandlingFetcher<OAuthProviderGrantInfo[]>(url),
    { shouldRetryOnError: false }
  );

  async function disconnect() {
    if (!selected || revoking) return;
    setRevoking(true);
    try {
      const response = await fetch(
        `/api/oauth-provider/grants/${encodeURIComponent(selected.id)}`,
        { method: "DELETE" }
      );
      if (!response.ok) throw new Error("OAuth provider disconnect failed");
      disconnectModal.toggle(false);
      await mutate();
    } catch {
      toast.error(t("connections.failed"));
    } finally {
      setRevoking(false);
    }
  }

  if (!enabled || !user) return null;

  return (
    <Section gap={3} height="fit" alignItems="stretch">
      <Content
        font="main-content-emphasis"
        title={t("connections.title")}
        description={t("connections.description")}
        width="full"
      />
      <Card border="solid" rounding={4}>
        <Section height="fit" alignItems="stretch">
          {error ? (
            <Text as="p" font="main-ui-body" color="text-04" role="alert">
              {t("connections.loadFailed")}
            </Text>
          ) : isLoading ? (
            <Text as="p" font="secondary-body" color="text-03" role="status">
              {t("connections.loading")}
            </Text>
          ) : !data?.length ? (
            <Text as="p" font="secondary-body" color="text-03">
              {t("connections.empty")}
            </Text>
          ) : (
            data.map((grant) => (
              <Section
                key={grant.id}
                flexDirection="row"
                justifyContent="between"
                alignItems="center"
                height="fit"
                wrap
              >
                <Section width="auto" height="fit" alignItems="start" gap={1}>
                  <Text
                    as="p"
                    font="main-content-emphasis"
                    color="text-05"
                    wordWrap="wrap-anywhere"
                  >
                    {grant.client_name}
                  </Text>
                  {grant.redirect_host && (
                    <Text
                      as="p"
                      font="secondary-body"
                      color="text-04"
                      wordWrap="wrap-anywhere"
                    >
                      {t("connections.sendsAccessTo", {
                        host: grant.redirect_host,
                      })}
                    </Text>
                  )}
                  <Text as="p" font="secondary-body" color="text-03">
                    {t("connections.expires", {
                      date: format.dateTime(new Date(grant.expires_at), {
                        dateStyle: "medium",
                        timeZone,
                      }),
                    })}
                  </Text>
                </Section>
                <Button
                  prominence="secondary"
                  icon={SvgUnplug}
                  aria-label={t("connections.disconnectAriaLabel", {
                    clientName: grant.client_name,
                  })}
                  disabled={revoking}
                  onClick={() => {
                    setSelected(grant);
                    disconnectModal.toggle(true);
                  }}
                >
                  {t("connections.disconnect")}
                </Button>
              </Section>
            ))
          )}
        </Section>
      </Card>
      <disconnectModal.Provider>
        {selected && (
          <ConfirmationModalLayout
            icon={SvgUnplug}
            title={t("connections.confirmTitle", {
              clientName: selected.client_name,
            })}
            hideCancel
            onClose={() => disconnectModal.toggle(false)}
            submit={
              <>
                <Button
                  prominence="secondary"
                  disabled={revoking}
                  onClick={() => disconnectModal.toggle(false)}
                >
                  {t("connections.cancel")}
                </Button>
                <Button
                  variant="danger"
                  disabled={revoking}
                  onClick={() => void disconnect()}
                >
                  {revoking
                    ? t("connections.pending")
                    : t("connections.disconnect")}
                </Button>
              </>
            }
          >
            <Text as="p" font="main-ui-body" color="text-04">
              {t("connections.confirmDescription")}
            </Text>
          </ConfirmationModalLayout>
        )}
      </disconnectModal.Provider>
    </Section>
  );
}
