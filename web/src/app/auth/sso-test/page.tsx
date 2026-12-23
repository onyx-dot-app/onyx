"use client";

import { Button, Text } from "@opal/components";
import { useSearchParams } from "@opal/navigation";
import { useTranslations } from "next-intl";
import AuthFlowContainer from "@/components/auth/AuthFlowContainer";
import { useSSOProviders } from "@/lib/sso/hooks";
import AuthNotice from "@/sections/auth/AuthNotice";

// Mirrors SignInTestFailure in backend/onyx/server/oidc_multi.py.
const FAILURES = [
  "denied",
  "invalid",
  "provider",
  "exchange",
  "identity",
] as const;

type Failure = (typeof FAILURES)[number];

function failureOf(value: string | null): Failure | null {
  return FAILURES.find((failure) => failure === value) ?? null;
}

/**
 * The end of an admin's sign-in test of an SSO provider, shown in the popup
 * that ran it. The backend redirects here. It made no user, link or session.
 */
export default function SSOSignInTestPage() {
  const t = useTranslations("auth.ssoTest");
  const searchParams = useSearchParams();
  const { data: providers } = useSSOProviders();
  const name = searchParams.get("provider");
  const email = searchParams.get("email");
  const failure = failureOf(searchParams.get("failure"));
  const answer = searchParams.get("answer");
  const provider =
    providers?.find((candidate) => candidate.name === name)?.display_name ??
    name ??
    "";

  const failureMessages = {
    denied: t("failure.denied"),
    invalid: t("failure.invalid"),
    provider: t("failure.provider"),
    exchange: t("failure.exchange"),
    identity: t("failure.identity"),
  } satisfies Record<Failure, string>;

  const succeeded = failure === null && email !== null;
  return (
    <AuthFlowContainer>
      <AuthNotice
        title={
          succeeded
            ? t("success.title", { provider })
            : t("failure.title", { provider })
        }
        description={
          succeeded
            ? t("success.description", { email })
            : failureMessages[failure ?? "invalid"]
        }
        details={
          !succeeded &&
          answer && (
            // The answer can hold a long URL, which must wrap inside the card.
            <div className="w-full min-w-0 wrap-anywhere">
              <Text as="p" font="main-ui-muted" color="text-03">
                {t("failure.providerAnswer", { answer })}
              </Text>
            </div>
          )
        }
      >
        <Button width="full" onClick={() => window.close()}>
          {t("closeButton.label")}
        </Button>
      </AuthNotice>
    </AuthFlowContainer>
  );
}
