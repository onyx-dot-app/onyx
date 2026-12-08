"use client";

import { useEffect, useRef } from "react";
import { useNavigation, useSearchParams } from "@opal/navigation";
import AuthFlowContainer from "@/components/auth/AuthFlowContainer";
import { authErrorPath, OAUTH_ATTEMPT_PARAM } from "@/lib/auth/paths";
import { finishOAuthSignIn } from "@/lib/auth/svc";
import { signInFailureCode } from "@/lib/auth/utils";
import SignInProgress from "@/sections/auth/SignInProgress";

/** Runs the Google callback once and goes where it says. Only playground
 * sign-ins reach this page. */
export default function OAuthFinishing() {
  const navigation = useNavigation();
  const attempt = useSearchParams().get(OAUTH_ATTEMPT_PARAM) ?? "";
  const started = useRef(false);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sends the single-use OAuth callback to the server once on load, then leaves through the router
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    finishOAuthSignIn(attempt).then(
      (location) => navigation.load(location, { replace: true }),
      (error: unknown) =>
        navigation.go(authErrorPath(signInFailureCode(error, true)), {
          replace: true,
        })
    );
  }, [attempt, navigation]);

  return (
    <AuthFlowContainer>
      <SignInProgress isPlayground />
    </AuthFlowContainer>
  );
}
