"use client";

import { useState } from "react";
import { useSWRConfig } from "swr";
import { useTranslations } from "next-intl";
import type { HostedPageState } from "@onyx-ai/shared/api";
import { Button } from "@opal/components";
import { SvgExternalLink } from "@opal/icons";
import { toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useNavigation } from "@opal/navigation";
import { fetchErrorDetail } from "@/lib/fetcher";
import { hostedPagePath, setChatArtifactHosted } from "@/lib/hostedPages/svc";
import { SWR_KEYS } from "@/lib/swr-keys";

interface OpenAsPageButtonProps {
  artifactId: string;
}

/** Hosts the user's own HTML chat file as a page, then opens the page in a new
 * tab. A file that is a page already only opens. */
export function OpenAsPageButton({ artifactId }: OpenAsPageButtonProps) {
  const t = useTranslations("chat.hostedPage.openButton");
  const navigation = useNavigation();
  const { mutate } = useSWRConfig();
  const [opening, setOpening] = useState(false);
  const open = async () => {
    // Popup blockers allow only a tab that opens in the click, before the
    // first await.
    const tab = window.open("about:blank", "_blank");
    setOpening(true);
    try {
      await setChatArtifactHosted(artifactId, true);
      // The file's tab in the panel now runs the page too.
      const state: HostedPageState = { hosted: true };
      void mutate(SWR_KEYS.hostedPageState(artifactId), state, {
        revalidate: false,
      });
      if (tab) tab.location.href = hostedPagePath(artifactId);
      else navigation.go(hostedPagePath(artifactId));
    } catch (cause) {
      tab?.close();
      toast.error(fetchErrorDetail(cause) ?? t("error"));
    } finally {
      setOpening(false);
    }
  };
  return (
    <Button
      icon={opening ? IconLoader : SvgExternalLink}
      prominence="tertiary"
      size="md"
      disabled={opening}
      tooltip={t("tooltip")}
      aria-label={t("tooltip")}
      aria-busy={opening}
      onClick={() => void open()}
    />
  );
}
