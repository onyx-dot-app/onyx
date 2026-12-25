"use client";

import { NavLink } from "@opal/navigation";
import { useRef } from "react";
import { useTranslations } from "next-intl";
import { SvgOnyxLogo } from "@opal/logos";
import useOnMount from "@/hooks/useOnMount";
import { useEarlyValues } from "@/lib/auth/earlyValues";
import { useSettings } from "@/lib/settings/hooks";
import { Text } from "@opal/components";

export default function AuthFlowContainer({
  children,
  authState,
  footerContent,
}: {
  children: React.ReactNode;
  authState?: "signup" | "login" | "join";
  footerContent?: React.ReactNode;
}) {
  const t = useTranslations("auth.flowContainer");
  const { appName, logoUrl } = useSettings();
  const rootRef = useRef<HTMLDivElement>(null);
  useEarlyValues(rootRef);
  // The server's HTML shows before the scripts run. Until then a key press
  // would be lost, and a form would submit natively, with the password in the
  // URL. So the page takes no input until React runs.
  const isHydrated = useOnMount();
  return (
    <div
      ref={rootRef}
      inert={!isHydrated}
      className="p-4 flex flex-col items-center justify-center min-h-screen bg-background"
    >
      <div className="w-full max-w-md flex items-start flex-col bg-background-tint-00 rounded-16 shadow-lg shadow-box-02 p-6">
        {logoUrl ? (
          <div
            className="aspect-square rounded-full overflow-hidden relative"
            style={{ height: 44 }}
          >
            <img
              alt={t("logo.alt")}
              src={logoUrl}
              // The URL holds the time, so the server's differs. React keeps it.
              suppressHydrationWarning
              className="object-cover object-center w-full h-full"
            />
          </div>
        ) : (
          <SvgOnyxLogo size={44} className="text-theme-primary-05" />
        )}
        <div className="w-full mt-3">{children}</div>
      </div>
      {authState === "login" && (
        <div className="text-sm mt-6 text-center w-full text-text-03 mainUiBody mx-auto">
          {footerContent ?? (
            <>
              <Text font="main-ui-body" color="text-03">
                {t("signupPrompt.text", { appName })}
              </Text>{" "}
              <NavLink
                href="/auth/signup"
                className="text-text-05 mainUiAction underline transition-colors duration-200"
              >
                {t("createAccountLink.label")}
              </NavLink>
            </>
          )}
        </div>
      )}
      {authState === "signup" && (
        <div className="text-sm mt-6 text-center w-full text-text-03 mainUiBody mx-auto">
          {t("signinPrompt.text")}{" "}
          <NavLink
            href="/auth/login?autoRedirectToSignup=false"
            className="text-text-05 mainUiAction underline transition-colors duration-200"
          >
            {t("signInLink.label")}
          </NavLink>
        </div>
      )}
    </div>
  );
}
