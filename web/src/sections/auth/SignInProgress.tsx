"use client";

import { MessageCard, Text } from "@opal/components";
import { IconLoader } from "@opal/loaders";
import { useTranslations } from "next-intl";
import AuthNotice from "@/sections/auth/AuthNotice";

interface SignInProgressProps {
  isPlayground: boolean;
}

/** Shown while a sign-in request runs. On the playground the request can build
 * a new workspace, which takes minutes, so the page says so. */
export default function SignInProgress({ isPlayground }: SignInProgressProps) {
  const t = useTranslations("auth.signInProgress");

  if (!isPlayground) {
    return (
      <Text as="p" font="main-content-body" color="text-03">
        {t("signingIn.text")}
      </Text>
    );
  }

  return (
    <AuthNotice
      title={t("settingUp.title")}
      description={t("settingUp.description")}
    >
      <MessageCard
        variant="pending"
        icon={IconLoader}
        title={t("settingUp.hint")}
      />
    </AuthNotice>
  );
}
