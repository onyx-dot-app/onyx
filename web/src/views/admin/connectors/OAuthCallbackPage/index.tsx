"use client";

import { usePathname, useSearchParams } from "@opal/navigation";
import { useEffect, useState } from "react";
import { getSourceMetadata, isValidSource } from "@/lib/connectors/utils";
import { SettingsLayouts } from "@opal/layouts";
import { Text } from "@opal/components";
import { ValidSources } from "@/lib/connectors/types/source";
import CardSection from "@/components/admin/CardSection";
import { handleOAuthAuthorizationResponse } from "@/lib/oauth_utils";
import { SvgKey } from "@opal/icons";
import { useTranslations } from "next-intl";
import { withDesktopOAuthHandoff } from "@/sections/oauth/DesktopOAuthHandoff";
import { reportOAuthCallback } from "@/lib/oauth/launch";

function OAuthCallbackPageContent() {
  const t = useTranslations("admin.connectorsList");
  const pathname = usePathname();
  const searchParams = useSearchParams();

  const [statusMessage, setStatusMessage] = useState(
    t("oauth.processing.title")
  );
  const [statusDetails, setStatusDetails] = useState(
    t("oauth.processing.description")
  );
  const [redirectUrl, setRedirectUrl] = useState<string | null>(null);
  const [isError, setIsError] = useState(false);
  const [pageTitle, setPageTitle] = useState(t("oauthCallback.page.title"));

  const code = searchParams.get("code");
  const state = searchParams.get("state");

  const connector = pathname.split("/")[3];

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sends the OAuth callback code and state from the URL to the server on load
  useEffect(() => {
    const onFirstLoad = async () => {
      if (!code || !state) {
        setStatusMessage(t("oauthCallback.malformed.title"));
        setStatusDetails(
          !code
            ? t("oauthCallback.malformed.missingCode")
            : t("oauthCallback.malformed.missingState")
        );
        setIsError(true);
        return;
      }

      if (!connector) {
        setStatusMessage(
          t("oauth.invalidSource.title", { source: String(connector) })
        );
        setStatusDetails(
          t("oauth.invalidSource.description", {
            source: String(connector),
          })
        );
        setIsError(true);
        return;
      }

      const sourceType = connector.replaceAll("-", "_");
      if (!isValidSource(sourceType)) {
        setStatusMessage(
          t("oauth.invalidSource.title", { source: sourceType })
        );
        setStatusDetails(
          t("oauth.invalidSource.description", { source: sourceType })
        );
        setIsError(true);
        return;
      }

      const sourceMetadata = getSourceMetadata(sourceType as ValidSources);
      setPageTitle(
        t("oauthCallback.authorize.title", {
          source: sourceMetadata.displayName,
        })
      );

      setStatusMessage(t("oauth.processing.title"));
      setStatusDetails(t("oauthCallback.authorizing.description"));
      setIsError(false); // Ensure no error state during loading

      try {
        const response = await handleOAuthAuthorizationResponse(
          connector,
          code,
          state
        );

        if (!response) {
          throw new Error("Empty response from OAuth server.");
        }
        if (reportOAuthCallback(state, true)) return;

        setStatusMessage(t("oauthCallback.success.title"));

        if (response.finalize_url) {
          setRedirectUrl(response.finalize_url);
          setStatusDetails(
            t("oauthCallback.success.additionalSteps.description", {
              source: sourceMetadata.displayName,
            })
          );
        } else {
          setRedirectUrl(response.redirect_on_success);
          setStatusDetails(
            t("oauthCallback.success.description", {
              source: sourceMetadata.displayName,
            })
          );
        }
        setIsError(false);
      } catch (error) {
        console.error("OAuth error:", error);
        if (reportOAuthCallback(state, false)) return;
        setStatusMessage(t("oauth.error.title"));
        setStatusDetails(t("oauthCallback.error.description"));
        setIsError(true);
      }
    };

    onFirstLoad();
  }, [code, state, connector, t]);

  return (
    <SettingsLayouts.Root width="sm">
      <SettingsLayouts.Header icon={SvgKey} title={pageTitle} divider />
      <SettingsLayouts.Body>
        <CardSection>
          <Text as="p" font="heading-section" color="text-05">
            {statusMessage}
          </Text>
          <Text as="p" color="text-03">
            {statusDetails}
          </Text>
          {redirectUrl && !isError && (
            <div className="mt-4">
              <p className="text-sm">
                {t.rich("oauthCallback.continue.message", {
                  link: (chunks) => (
                    <a href={redirectUrl} className="underline">
                      {chunks}
                    </a>
                  ),
                })}
              </p>
            </div>
          )}
        </CardSection>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}

export default withDesktopOAuthHandoff(OAuthCallbackPageContent);
