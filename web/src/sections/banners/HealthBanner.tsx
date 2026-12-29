"use client";

import useSWR from "swr";
import { useTranslations } from "next-intl";
import {
  errorHandlingFetcher,
  RedirectError,
  retryUnlessAuthError,
} from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { MessageCard, Text } from "@opal/components";
import { useSettings } from "@/lib/settings/hooks";

// The cover blocks the page, so it must go soon after the backend is back. The
// spread keeps the tabs that lost it together from asking together.
const retryHealth = retryUnlessAuthError(() => 3000 * (0.5 + Math.random()));

export default function HealthBanner() {
  const t = useTranslations("chat.banners");
  const { appName } = useSettings();
  const { error } = useSWR(SWR_KEYS.health, errorHandlingFetcher, {
    onErrorRetry: retryHealth,
  });

  if (!error || error instanceof RedirectError) {
    return null;
  }

  const errorMessage = error instanceof Error ? error.message : String(error);

  return (
    <div className="z-banner fixed inset-0 bg-background-neutral-01/80">
      <div className="p-2">
        <MessageCard
          variant="error"
          title={t("healthBanner.backendUnavailable.title")}
          description={t("healthBanner.backendUnavailable.description", {
            appName,
          })}
          bottomChildren={
            <div className="px-2">
              <Text>{errorMessage}</Text>
            </div>
          }
        />
      </div>
    </div>
  );
}
