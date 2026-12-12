"use client";

import { useEffect, useRef } from "react";
import { useNavigation } from "@opal/navigation";
import AuthFlowContainer from "@/components/auth/AuthFlowContainer";
import { authErrorPath } from "@/lib/auth/paths";
import { finishOAuthSignIn } from "@/lib/auth/svc";
import { signInFailureCode } from "@/lib/auth/utils";
import SignInProgress from "@/sections/auth/SignInProgress";

/** Runs the Google callback once and goes where it says. Only playground
 * sign-ins reach this page. */
export default function OAuthFinishing() {
  const navigation = useNavigation();
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    finishOAuthSignIn().then(
      (location) => navigation.load(location, { replace: true }),
      (error: unknown) =>
        navigation.go(authErrorPath(signInFailureCode(error, true)), {
          replace: true,
        })
    );
  }, [navigation]);

  return (
    <AuthFlowContainer>
      <SignInProgress isPlayground />
    </AuthFlowContainer>
  );
}
