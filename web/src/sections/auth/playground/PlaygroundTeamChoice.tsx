"use client";

import { useState } from "react";
import { Button } from "@opal/components";
import { type LinkProps, useNavigation } from "@opal/navigation";
import { useTranslations } from "next-intl";
import { loginPath } from "@/lib/auth/paths";
import AuthNotice from "@/sections/auth/AuthNotice";

interface PlaygroundTeamChoiceProps {
  /** Where "Start a new team" goes: a link, or a click handler. */
  startNewTeam: LinkProps | { onClick: () => void };
  /** Holds both buttons while a new team is being started. */
  disabled?: boolean;
}

/** A team from the domain has a running trial: start a new team, or join it by asking its admin for an invite. */
export default function PlaygroundTeamChoice({
  startNewTeam,
  disabled = false,
}: PlaygroundTeamChoiceProps) {
  const t = useTranslations("auth.error");
  const navigation = useNavigation();
  const [joinChosen, setJoinChosen] = useState(false);

  if (joinChosen) {
    return (
      <AuthNotice
        title={t("playgroundHeading.title")}
        description={t("code.playgroundAskAdmin")}
      >
        <Button
          prominence="secondary"
          width="full"
          {...navigation.linkTo(loginPath({ autoRedirectToSso: false }))}
        >
          {t("returnToLoginButton.label")}
        </Button>
      </AuthNotice>
    );
  }

  return (
    <AuthNotice
      title={t("playgroundHeading.title")}
      description={t("code.playgroundActiveTenant")}
    >
      <Button width="full" disabled={disabled} {...startNewTeam}>
        {t("startNewTeamButton.label")}
      </Button>
      <Button
        prominence="secondary"
        width="full"
        disabled={disabled}
        onClick={() => setJoinChosen(true)}
      >
        {t("joinTeamButton.label")}
      </Button>
    </AuthNotice>
  );
}
