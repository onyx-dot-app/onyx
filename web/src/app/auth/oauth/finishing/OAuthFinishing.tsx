"use client";

import { useEffect, useRef } from "react";
import { useNavigation, useSearchParams } from "@opal/navigation";
import AuthFlowContainer from "@/components/auth/AuthFlowContainer";
import { authErrorPath } from "@/lib/auth/paths";
import { finishOAuthSignIn } from "@/lib/auth/svc";
import { signInFailureCode } from "@/lib/auth/utils";
import SignInProgress from "@/sections/auth/SignInProgress";

/** Runs the Google callback once, with the query Google returned, and goes
 * where it says. Only playground sign-ins reach this page. */
export default function OAuthFinishing() {
  const navigation = useNavigation();
  const query = useSearchParams().toString();
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    finishOAuthSignIn(query).then(
      (location) => navigation.load(location, { replace: true }),
      (error: unknown) =>
        navigation.go(authErrorPath(signInFailureCode(error, true)), {
          replace: true,
        })
    );
  }, [query, navigation]);

  return (
    <AuthFlowContainer>
      <SignInProgress isPlayground />
    </AuthFlowContainer>
  );
}
