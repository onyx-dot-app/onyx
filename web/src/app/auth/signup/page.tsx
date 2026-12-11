import { cookies } from "next/headers";
import { redirect } from "@opal/navigation";
import { User } from "@/lib/types";
import { getCurrentUserSS } from "@/lib/users/svcSS";
import { getAuthTypeMetadataSS, getAuthUrlSS } from "@/lib/auth/svcSS";
import {
  SIGNUP_CODE_COOKIE_NAME,
  SIGNUP_CODE_PARAM,
  START_NEW_TEAM_PARAM,
} from "@/lib/auth/paths";
import { AuthTypeMetadata } from "@/lib/auth/types";
import { showsPlaygroundCard, showsSignupCodeNotice } from "@/lib/auth/utils";
import { EmailPasswordForm, SignInButton } from "@/lib/auth/components";
import MagicLinkSignIn from "@/app/auth/login/MagicLinkSignIn";
import AuthFlowContainer from "@/components/auth/AuthFlowContainer";
import ReferralSourceSelector from "./ReferralSourceSelector";
import AuthErrorDisplay from "@/components/auth/AuthErrorDisplay";
import PlaygroundSignInCard from "@/sections/auth/playground/PlaygroundSignInCard";
import PlaygroundSignInForm from "@/sections/auth/playground/PlaygroundSignInForm";
import SignupCodeNotice from "@/sections/auth/SignupCodeNotice";
import { Text } from "@opal/components";
import { AuthLayouts } from "@opal/layouts";
import { cn } from "@opal/utils";
import { getTranslations } from "next-intl/server";
import { fetchAppName } from "@/lib/app/svcSS";

const Page = async (props: {
  searchParams?: Promise<{ [key: string]: string | string[] | undefined }>;
}) => {
  const t = await getTranslations("auth");
  const searchParams = await props.searchParams;
  const nextUrl = Array.isArray(searchParams?.next)
    ? searchParams?.next[0]
    : searchParams?.next || null;

  const defaultEmail = Array.isArray(searchParams?.email)
    ? searchParams?.email[0]
    : searchParams?.email || null;

  const startNewTeam = searchParams?.[START_NEW_TEAM_PARAM] === "true";

  // catch cases where the backend is completely unreachable here
  // without try / catch, will just raise an exception and the page
  // will not render
  let authTypeMetadata: AuthTypeMetadata | null = null;
  let currentUser: User | null = null;
  try {
    [authTypeMetadata, currentUser] = await Promise.all([
      getAuthTypeMetadataSS(),
      getCurrentUserSS(),
    ]);
  } catch (e) {
    console.log(`Some fetch failed for the login page - ${e}`);
  }

  if (currentUser && currentUser.is_active && !currentUser.is_anonymous_user) {
    if (!authTypeMetadata?.requiresVerification || currentUser.is_verified) {
      return redirect("/app");
    }
    return redirect("/auth/waiting-on-verification");
  }
  const cloud = authTypeMetadata?.multiTenant === true;
  const magicLinkEnabled = authTypeMetadata?.magicLinkEnabled === true;

  if (authTypeMetadata?.multiTenant !== false && !cloud) {
    return redirect("/app");
  }

  if (!cloud && authTypeMetadata?.passwordAuthEnabled === false) {
    return redirect("/auth/login");
  }

  let authUrl: string | null = null;
  if (cloud && authTypeMetadata) {
    authUrl = await getAuthUrlSS(
      authTypeMetadata.multiTenant,
      null,
      startNewTeam
    );
  }

  if (showsPlaygroundCard(authTypeMetadata)) {
    return (
      <PlaygroundSignInCard>
        <AuthErrorDisplay searchParams={searchParams} />
        <PlaygroundSignInForm
          authUrl={authUrl}
          nextUrl={nextUrl ?? null}
          startNewTeam={startNewTeam}
          defaultEmail={defaultEmail}
        >
          <ReferralSourceSelector />
        </PlaygroundSignInForm>
      </PlaygroundSignInCard>
    );
  }

  const appName = await fetchAppName();

  // The proxy sets the cookie on the response to a sign-up link, so the first
  // render sees only the query parameter.
  const hasSignupCode =
    Boolean(searchParams?.[SIGNUP_CODE_PARAM]) ||
    (await cookies()).has(SIGNUP_CODE_COOKIE_NAME);
  const signupCodeNotice = showsSignupCodeNotice(authTypeMetadata, {
    hasSignupCode,
    invitedEmail: defaultEmail ?? null,
  });

  return (
    <AuthFlowContainer authState="signup">
      <AuthErrorDisplay searchParams={searchParams} />

      <>
        <div className="absolute top-10x w-full"></div>
        <div
          className={cn(
            "flex w-full flex-col justify-start",
            cloud ? "" : "gap-6"
          )}
        >
          <div className="w-full">
            <Text as="p" font="heading-headline" color="text-05">
              {cloud
                ? t("signup.cloudSignupHeading.title")
                : t("signup.createAccountHeading.title")}
            </Text>
            <Text as="p" color="text-03">
              {t("signup.subtitle.text", { appName })}
            </Text>
          </div>
          {signupCodeNotice && (
            <div className="w-full mt-6">
              <SignupCodeNotice />
            </div>
          )}
          {cloud && authUrl && (
            <div className="w-full justify-center mt-6">
              <SignInButton authorizeUrl={authUrl} />
              <div className="flex items-center w-full my-4">
                <div className="grow border-t border-border-01" />
                <div className="mx-2">
                  <Text as="p" font="main-ui-muted" color="text-03">
                    {t("signup.orDivider.text")}
                  </Text>
                </div>
                <div className="grow border-t border-border-01" />
              </div>
            </div>
          )}

          {cloud && (
            <>
              <div className="w-full flex flex-col mb-3">
                <ReferralSourceSelector />
              </div>
            </>
          )}

          {cloud && magicLinkEnabled ? (
            <MagicLinkSignIn
              nextUrl={nextUrl ?? null}
              startNewTeam={startNewTeam}
              defaultEmail={defaultEmail}
            />
          ) : (
            <EmailPasswordForm
              label="create"
              shouldVerify={authTypeMetadata?.requiresVerification}
              nextUrl={nextUrl}
              defaultEmail={defaultEmail}
            />
          )}
          {!cloud && magicLinkEnabled && (
            <>
              <AuthLayouts.OrSeparator title={t("signup.orDivider.text")} />
              <MagicLinkSignIn
                nextUrl={nextUrl ?? null}
                defaultEmail={defaultEmail}
              />
            </>
          )}
        </div>
      </>
    </AuthFlowContainer>
  );
};

export default Page;
