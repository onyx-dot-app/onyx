"use client";

import AuthFlowContainer from "@/components/auth/AuthFlowContainer";
import { Button, Text } from "@opal/components";
import { useNavigation } from "@opal/navigation";
import { richNodes } from "@opal/utils";
import { useTranslations } from "next-intl";

import { CONTACT_SALES_URL, NEXT_PUBLIC_CLOUD_ENABLED } from "@/lib/constants";
import { loginPath, signupPath } from "@/lib/auth/paths";
import {
  CLOUD_SIGNUP_CODE_REQUIRED,
  MagicLinkRefusal,
  PlaygroundSignupNotice,
} from "@/lib/auth/types";
import {
  isPlaygroundSignupNotice,
  isStaleSsoStateError,
} from "@/lib/auth/utils";
import AuthNotice from "@/sections/auth/AuthNotice";
import PlaygroundTeamChoice from "@/sections/auth/playground/PlaygroundTeamChoice";

// Raw IdP/OAuth error codes that map to a friendlier translated message.
// Stale-state codes get their own message. Any other code is shown as-is.
// PLAYGROUND_* codes are not errors: the playground refused or delayed a
// sign-up and this page tells the person what to do next.
// CLOUD_SIGNUP_CODE_REQUIRED is the same for Cloud: a new workspace needs a
// sign-up link.
const KNOWN_ERROR_CODES = [
  "OAUTH_USER_ALREADY_EXISTS",
  "LOGIN_BAD_CREDENTIALS",
  "access_denied",
  "login_required",
  "consent_required",
  "interaction_required",
  "invalid_scope",
  "server_error",
  "temporarily_unavailable",
  "PLAYGROUND_EMAIL_USED",
  "PLAYGROUND_FREE_MAIL",
  "PLAYGROUND_LIMIT_REACHED",
  "PLAYGROUND_CHECK_FAILED",
  PlaygroundSignupNotice.STILL_BUILDING,
  PlaygroundSignupNotice.SIGNUP_FULL,
  CLOUD_SIGNUP_CODE_REQUIRED,
  "MAGIC_LINK_INVALID",
  "MAGIC_LINK_WRONG_EMAIL",
  "MAGIC_LINK_USE_SSO",
] as const;

const TEAM_CHOICE_CODE = "PLAYGROUND_ACTIVE_TENANT";

type KnownErrorCode = (typeof KNOWN_ERROR_CODES)[number];

function isKnownErrorCode(value: string): value is KnownErrorCode {
  // SAFETY: the cast only widens the argument for the readonly-array
  // `includes` signature; membership is still checked at runtime.
  return KNOWN_ERROR_CODES.includes(value as KnownErrorCode);
}

function resolveMessage(
  raw: string | null,
  messages: Record<KnownErrorCode, string>
): string | null {
  if (!raw) return null;
  return isKnownErrorCode(raw) ? messages[raw] : raw;
}

interface AuthErrorContentProps {
  message: string | null;
}

function AuthErrorContent({ message: rawMessage }: AuthErrorContentProps) {
  const t = useTranslations("auth");
  const navigation = useNavigation();
  const errorCodeMessages = {
    OAUTH_USER_ALREADY_EXISTS: t("error.code.oauthUserAlreadyExists"),
    LOGIN_BAD_CREDENTIALS: t("error.code.loginBadCredentials"),
    access_denied: t("error.code.accessDenied"),
    login_required: t("error.code.loginRequired"),
    consent_required: t("error.code.consentRequired"),
    interaction_required: t("error.code.interactionRequired"),
    invalid_scope: t("error.code.invalidScope"),
    server_error: t("error.code.serverError"),
    temporarily_unavailable: t("error.code.temporarilyUnavailable"),
    PLAYGROUND_EMAIL_USED: t("error.code.playgroundEmailUsed"),
    PLAYGROUND_FREE_MAIL: t("error.code.playgroundFreeMail"),
    PLAYGROUND_LIMIT_REACHED: t("error.code.playgroundLimitReached"),
    PLAYGROUND_CHECK_FAILED: t("error.code.playgroundCheckFailed"),
    PLAYGROUND_STILL_BUILDING: t("error.code.playgroundStillBuilding"),
    PLAYGROUND_SIGNUP_FULL: t("error.code.playgroundSignupFull"),
    CLOUD_SIGNUP_CODE_REQUIRED: t("error.code.cloudSignupCodeRequired"),
    MAGIC_LINK_INVALID: t("error.code.magicLinkInvalid"),
    MAGIC_LINK_WRONG_EMAIL: t("error.code.magicLinkWrongEmail"),
    MAGIC_LINK_USE_SSO: t("magicLink.useSso.error"),
  } satisfies Record<KnownErrorCode, string>;

  if (rawMessage === TEAM_CHOICE_CODE) {
    return (
      <AuthFlowContainer>
        <PlaygroundTeamChoice
          startNewTeam={navigation.linkTo(signupPath({ startNewTeam: true }))}
        />
      </AuthFlowContainer>
    );
  }

  // Playground refusals point to sales, and so does Cloud's. A playground
  // notice only says what happens next.
  const isPlayground = rawMessage?.startsWith("PLAYGROUND_") ?? false;
  const isNotice = isPlaygroundSignupNotice(rawMessage);
  const isCloudSignupRefusal = rawMessage === CLOUD_SIGNUP_CODE_REQUIRED;
  const pointsToSales = (isPlayground && !isNotice) || isCloudSignupRefusal;
  const message = isStaleSsoStateError(rawMessage)
    ? t("error.code.staleSignIn")
    : resolveMessage(rawMessage, errorCodeMessages);
  // Held on the button: the IdP just failed, so no bounce back to it.
  const backToLogin = navigation.linkTo(
    loginPath({ autoRedirectToSso: false })
  );
  const isRefusedLink =
    rawMessage === MagicLinkRefusal.INVALID ||
    rawMessage === MagicLinkRefusal.WRONG_EMAIL;

  let title = t("error.heading.title");
  if (isPlayground) title = t("error.playgroundHeading.title");
  if (isCloudSignupRefusal) title = t("error.cloudSignupHeading.title");

  let actions: React.ReactNode;
  if (pointsToSales) {
    actions = (
      <>
        <Button
          href={CONTACT_SALES_URL}
          target="_blank"
          rel="noopener noreferrer"
          width="full"
        >
          {t("error.contactSalesButton.label")}
        </Button>
        <Button prominence="secondary" {...backToLogin} width="full">
          {t("error.returnToLoginButton.label")}
        </Button>
      </>
    );
  } else if (rawMessage === MagicLinkRefusal.USE_SSO) {
    // SSO is the way in here, so the login page may start it at once.
    actions = (
      <Button {...navigation.linkTo(loginPath())} width="full">
        {t("login.ssoSignInButton.label")}
      </Button>
    );
  } else {
    actions = (
      <Button {...backToLogin} width="full">
        {isRefusedLink
          ? t("error.newLinkButton.label")
          : t("error.returnToLoginButton.label")}
      </Button>
    );
  }

  return (
    <AuthFlowContainer>
      <AuthNotice
        title={title}
        description={message ?? t("error.heading.description")}
        details={
          !message && (
            <>
              <Text as="p" font="main-ui-action" color="text-04">
                {t("error.possibleIssues.title")}
              </Text>
              <ul className="list-disc ps-5">
                <Text as="li" font="main-ui-muted" color="text-03">
                  {t("error.credentialsIssue.description")}
                </Text>
                <Text as="li" font="main-ui-muted" color="text-03">
                  {t("error.systemDisruptionIssue.description")}
                </Text>
                <Text as="li" font="main-ui-muted" color="text-03">
                  {t("error.accessRestrictionIssue.description")}
                </Text>
              </ul>
            </>
          )
        }
        footer={
          // The refusal pages point to sales instead.
          !pointsToSales &&
          !isNotice && (
            <Text as="p" font="main-ui-muted" color="text-03">
              {NEXT_PUBLIC_CLOUD_ENABLED
                ? richNodes(
                    t.rich("error.cloudSupportPrompt.text", {
                      link: (chunks) => (
                        <a
                          href="mailto:support@onyx.app"
                          className="text-action-selection-05"
                        >
                          {chunks}
                        </a>
                      ),
                    })
                  )
                : t("error.selfHostedSupportPrompt.text")}
            </Text>
          )
        }
      >
        {actions}
      </AuthNotice>
    </AuthFlowContainer>
  );
}

export default AuthErrorContent;
