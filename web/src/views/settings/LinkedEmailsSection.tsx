"use client";

import { useCallback, useState } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { useNavigation } from "@opal/navigation";
import type {
  AtlassianLinkStartResponse,
  LinkedEmailsResponse,
} from "@onyx-ai/shared/api";
import {
  ConfirmationModalLayout,
  ContentAction,
  Section,
  toast,
  useToastFromQuery,
} from "@opal/layouts";
import { Button, Text, useCreateModal } from "@opal/components";
import { SvgArrowExchange, SvgUnplug } from "@opal/icons";
import { LineLoader } from "@opal/loaders";
import {
  errorHandlingFetcher,
  fetchErrorDetail,
  fetchErrorFrom,
} from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import SettingsSection from "@/views/settings/SettingsSection";

const ATLASSIAN_START_API = "/api/user/linked-emails/atlassian/start";
const ATLASSIAN_UNLINK_API = "/api/user/linked-emails/atlassian";

export default function LinkedEmailsSection() {
  const t = useTranslations("settings.linkedEmails");
  const navigation = useNavigation();
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const { data, isLoading, mutate } = useSWR<LinkedEmailsResponse>(
    enterpriseTier ? SWR_KEYS.linkedEmails : null,
    errorHandlingFetcher
  );
  const [isStarting, setIsStarting] = useState(false);
  const [isUnlinking, setIsUnlinking] = useState(false);
  const unlinkModal = useCreateModal();

  // The API's Atlassian callback redirects here with one of these.
  useToastFromQuery({
    atlassian_linked: { message: t("toasts.linked"), type: "success" },
    atlassian_link_already_yours: { message: t("toasts.alreadyYours") },
    atlassian_link_cancelled: { message: t("toasts.cancelled") },
    atlassian_link_conflict: { message: t("toasts.conflict"), type: "error" },
    atlassian_link_failed: { message: t("toasts.failed"), type: "error" },
  });

  const startAtlassianLink = useCallback(async () => {
    setIsStarting(true);
    try {
      const response = await fetch(ATLASSIAN_START_API, { method: "POST" });
      if (!response.ok) {
        throw await fetchErrorFrom(response, t("toasts.startFailed"));
      }
      const { authorization_url }: AtlassianLinkStartResponse =
        await response.json();
      navigation.load(authorization_url);
    } catch (error) {
      toast.error(fetchErrorDetail(error) ?? t("toasts.startFailed"));
      setIsStarting(false);
    }
  }, [navigation, t]);

  const unlinkAtlassian = useCallback(async () => {
    setIsUnlinking(true);
    try {
      const response = await fetch(ATLASSIAN_UNLINK_API, { method: "DELETE" });
      if (!response.ok) {
        throw await fetchErrorFrom(response, t("toasts.unlinkFailed"));
      }
      unlinkModal.toggle(false);
      await mutate();
    } catch (error) {
      toast.error(fetchErrorDetail(error) ?? t("toasts.unlinkFailed"));
    } finally {
      setIsUnlinking(false);
    }
  }, [mutate, t, unlinkModal]);

  if (isLoading) {
    return (
      <SettingsSection title={t("title")} description={t("description")}>
        <LineLoader lines={2} width="1/2" />
      </SettingsSection>
    );
  }
  if (!data) return null;
  const identityProviderEmails = data.linked_emails.filter(
    (link) => link.source === "SCIM"
  );
  const atlassianEmail = data.linked_emails.find(
    (link) => link.source === "ATLASSIAN"
  )?.email;
  const showAtlassian = data.atlassian_link_available || !!atlassianEmail;
  if (identityProviderEmails.length === 0 && !showAtlassian) return null;

  return (
    <>
      <unlinkModal.Provider>
        <ConfirmationModalLayout
          icon={SvgUnplug}
          title={t("unlinkModal.title")}
          onClose={() => unlinkModal.toggle(false)}
          submit={
            <Button
              disabled={isUnlinking}
              variant="danger"
              onClick={() => void unlinkAtlassian()}
            >
              {isUnlinking
                ? t("unlinkModal.unlinking")
                : t("unlinkModal.submit")}
            </Button>
          }
        >
          <Section gap={2} alignItems="start">
            <Text as="p" font="main-ui-body" color="text-05">
              {t("unlinkModal.description", { email: atlassianEmail ?? "" })}
            </Text>
          </Section>
        </ConfirmationModalLayout>
      </unlinkModal.Provider>

      <SettingsSection title={t("title")} description={t("description")}>
        {identityProviderEmails.map((link) => (
          <ContentAction
            key={link.email}
            font="main-ui-action"
            title={link.email}
            description={t("identityProvider.description")}
            width="full"
            padding={0}
            center
          />
        ))}
        {showAtlassian && (
          <ContentAction
            font="main-ui-action"
            title={t("atlassian.title")}
            description={
              atlassianEmail
                ? t("atlassian.linked", { email: atlassianEmail })
                : t("atlassian.notLinked")
            }
            width="full"
            padding={0}
            center
            rightChildren={
              atlassianEmail ? (
                <Button
                  disabled={isUnlinking}
                  icon={SvgUnplug}
                  prominence="tertiary"
                  size="sm"
                  aria-label={t("atlassian.unlinkAriaLabel")}
                  onClick={() => unlinkModal.toggle(true)}
                />
              ) : (
                <Button
                  disabled={isStarting}
                  prominence="internal"
                  rightIcon={SvgArrowExchange}
                  onClick={() => void startAtlassianLink()}
                >
                  {t("atlassian.connectButton")}
                </Button>
              )
            }
          />
        )}
      </SettingsSection>
    </>
  );
}
