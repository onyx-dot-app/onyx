"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Formik } from "formik";
import * as Yup from "yup";
import { AuthLayouts, InputVertical } from "@opal/layouts";
import { useNavigation, useSearchParams } from "@opal/navigation";
import { useTranslations } from "next-intl";
import AuthFlowContainer from "@/components/auth/AuthFlowContainer";
import InputTypeInField from "@/refresh-components/form/InputTypeInField";
import { authErrorPath } from "@/lib/auth/paths";
import { redeemMagicLink } from "@/lib/auth/svc";
import { MagicLinkRefusal } from "@/lib/auth/types";
import { signInFailureCode, validateInternalRedirect } from "@/lib/auth/utils";
import AuthNotice from "@/sections/auth/AuthNotice";
import SignInProgress from "@/sections/auth/SignInProgress";
import PlaygroundTeamChoice from "@/sections/auth/playground/PlaygroundTeamChoice";

const CONFIRM_EMAIL_FIELD = "magicLinkConfirmEmail";

interface ConfirmValues {
  [CONFIRM_EMAIL_FIELD]: string;
}

interface MagicLinkRedeemProps {
  isPlayground: boolean;
}

/** Redeems the emailed token once, then signs in, asks for the address when
 * the link was opened in another browser, asks the playground's join-or-new
 * question, or shows why the link was refused. */
export default function MagicLinkRedeem({
  isPlayground,
}: MagicLinkRedeemProps) {
  const t = useTranslations("auth");
  const tPlaceholders = useTranslations("common.placeholders");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  const token = searchParams.get("token");
  const started = useRef(false);
  const [confirmingEmail, setConfirmingEmail] = useState(false);
  const [teamChoiceToken, setTeamChoiceToken] = useState<string | null>(null);

  const confirmSchema = Yup.object({
    [CONFIRM_EMAIL_FIELD]: Yup.string()
      .trim()
      .email(t("login.ssoEmailInvalid.error"))
      .required(t("login.ssoEmailRequired.error")),
  });

  const redeem = useCallback(
    async (value: string, email?: string) => {
      try {
        const result = await redeemMagicLink(value, email);
        if (result.state === "confirm_email") {
          setConfirmingEmail(true);
          return;
        }
        if (result.state === "team_choice") {
          setConfirmingEmail(false);
          setTeamChoiceToken(result.team_choice_token);
          return;
        }
        navigation.load(validateInternalRedirect(result.next_url) ?? "/app", {
          replace: true,
        });
      } catch (exc) {
        navigation.go(authErrorPath(signInFailureCode(exc, isPlayground)), {
          replace: true,
        });
      }
    },
    [navigation, isPlayground]
  );

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- redeems the one-time emailed token with the server once on mount
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    if (!token) {
      navigation.go(authErrorPath(MagicLinkRefusal.INVALID), {
        replace: true,
      });
      return;
    }
    void redeem(token);
  }, [token, redeem, navigation]);

  if (confirmingEmail && token) {
    return (
      <AuthFlowContainer>
        <AuthNotice
          title={t("magicLink.confirmEmail.title")}
          description={t("magicLink.confirmEmail.description")}
        >
          <Formik
            initialValues={{ [CONFIRM_EMAIL_FIELD]: "" }}
            validationSchema={confirmSchema}
            onSubmit={async (values: ConfirmValues) => {
              // The redeem may build a workspace, so its progress shows.
              setConfirmingEmail(false);
              await redeem(token, values[CONFIRM_EMAIL_FIELD].trim());
            }}
          >
            {({ isSubmitting, isValid, dirty }) => (
              <AuthLayouts.FormBody>
                <AuthLayouts.Fields>
                  <InputVertical
                    title={t("login.workEmailField.label")}
                    withLabel={CONFIRM_EMAIL_FIELD}
                  >
                    <InputTypeInField
                      name={CONFIRM_EMAIL_FIELD}
                      placeholder={tPlaceholders("email")}
                      data-testid="magic-link-confirm-email"
                      autoComplete="email"
                    />
                  </InputVertical>
                </AuthLayouts.Fields>
                <AuthLayouts.Submit
                  isSubmitting={isSubmitting}
                  isValid={isValid}
                  dirty={dirty}
                >
                  {t("login.continueButton.label")}
                </AuthLayouts.Submit>
              </AuthLayouts.FormBody>
            )}
          </Formik>
        </AuthNotice>
      </AuthFlowContainer>
    );
  }

  if (teamChoiceToken !== null) {
    return (
      <AuthFlowContainer>
        <PlaygroundTeamChoice
          startNewTeam={{
            onClick: () => {
              setTeamChoiceToken(null);
              void redeem(teamChoiceToken);
            },
          }}
        />
      </AuthFlowContainer>
    );
  }

  return (
    <AuthFlowContainer>
      <SignInProgress isPlayground={isPlayground} />
    </AuthFlowContainer>
  );
}
