"use client";

import { usePathname, useSearchParams } from "@opal/navigation";
import { useEffect, useState } from "react";
import { getSourceMetadata, isValidSource } from "@/lib/connectors/utils";
import { AdminPageTitle } from "@/components/admin/Title";
import { Button } from "@opal/components";
import { ConfluenceAccessibleResource } from "@/lib/types";
import { ValidSources } from "@/lib/connectors/types/source";
import CardSection from "@/components/admin/CardSection";
import {
  handleOAuthConfluenceFinalize,
  handleOAuthPrepareFinalization,
} from "@/lib/oauth_utils";
import { SelectorFormField } from "@/components/Field";
import { ErrorMessage, Field, Form, Formik } from "formik";
import * as Yup from "yup";
import { SvgKey } from "@opal/icons";
import { useTranslations } from "next-intl";

export default function OAuthFinalizePage() {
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
  const [isSubmitted, setIsSubmitted] = useState(false); // New state
  const [pageTitle, setPageTitle] = useState(t("oauthFinalize.page.title"));

  const [accessibleResources, setAccessibleResources] = useState<
    ConfluenceAccessibleResource[]
  >([]);

  // Extract query parameters
  const credentialParam = searchParams.get("credential");
  const credential = credentialParam ? parseInt(credentialParam, 10) : NaN;
  const connector = pathname.split("/")[3];

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sends the OAuth finalize request for the credential and connector in the URL on load
  useEffect(() => {
    const onFirstLoad = async () => {
      // Examples
      // connector (url segment)= "google-drive"
      // sourceType (for looking up metadata) = "google_drive"

      if (isNaN(credential) || !connector) {
        setStatusMessage(t("oauthFinalize.malformed.title"));
        setStatusDetails(t("oauthFinalize.malformed.description"));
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
        t("oauthFinalize.authorize.title", {
          source: sourceMetadata.displayName,
        })
      );

      setStatusMessage(t("oauth.processing.title"));
      setStatusDetails(t("oauthFinalize.loadingSites.description"));
      setIsError(false); // Ensure no error state during loading

      try {
        const response = await handleOAuthPrepareFinalization(
          connector,
          credential
        );

        if (!response) {
          throw new Error("Empty response from OAuth server.");
        }

        setAccessibleResources(response.accessible_resources);

        setStatusMessage(t("oauthFinalize.selectSite.title"));
        setStatusDetails("");

        setIsError(false);
      } catch (error) {
        console.error("OAuth finalization error:", error);
        setStatusMessage(t("oauth.error.title"));
        setStatusDetails(t("oauthFinalize.error.description"));
        setIsError(true);
      }
    };

    onFirstLoad();
  }, [credential, connector, t]);

  return (
    <div className="mx-auto h-screen flex flex-col">
      <AdminPageTitle title={pageTitle} icon={SvgKey} />

      <div className="flex-1 flex flex-col items-center justify-center">
        <CardSection className="max-w-md w-[500px] h-[250px] p-8">
          <h1 className="text-2xl font-bold mb-4">{statusMessage}</h1>
          <p className="text-text-500">{statusDetails}</p>

          <Formik
            initialValues={{
              credential_id: credential,
              cloud_id: "",
              cloud_name: "",
              cloud_url: "",
            }}
            validationSchema={Yup.object().shape({
              credential_id: Yup.number().required(
                t("oauthFinalize.credentialId.required")
              ),
              cloud_id: Yup.string().required(
                t("oauthFinalize.cloudId.required")
              ),
              cloud_name: Yup.string().required(
                t("oauthFinalize.cloudName.required")
              ),
              cloud_url: Yup.string().required(
                t("oauthFinalize.cloudUrl.required")
              ),
            })}
            validateOnMount
            onSubmit={async (values, formikHelpers) => {
              formikHelpers.setSubmitting(true);
              try {
                if (!values.cloud_id) {
                  throw new Error("Cloud ID is required.");
                }

                if (!values.cloud_name) {
                  throw new Error("Cloud URL is required.");
                }

                if (!values.cloud_url) {
                  throw new Error("Cloud URL is required.");
                }

                const response = await handleOAuthConfluenceFinalize(
                  values.credential_id,
                  values.cloud_id,
                  values.cloud_name,
                  values.cloud_url
                );
                formikHelpers.setSubmitting(false);

                if (response) {
                  setRedirectUrl(response.redirect_url);
                  setStatusMessage(t("oauthFinalize.finalized.title"));
                }

                setIsSubmitted(true); // Mark as submitted
              } catch (error) {
                console.error(error);
                setStatusMessage(t("oauthFinalize.submitError.title"));
                setStatusDetails(t("oauthFinalize.submitError.description"));
                setIsError(true);
                formikHelpers.setSubmitting(false);
              }
            }}
          >
            {({ isSubmitting, isValid, setValues }) => (
              <Form>
                {/* Debug info
                <div className="mb-4 p-2 bg-gray-100 rounded-sm text-xs">
                  <pre>
                    isValid: {String(isValid)}
                    errors: {JSON.stringify(errors, null, 2)}
                    values: {JSON.stringify(values, null, 2)}
                  </pre>
                </div> */}

                <Field type="hidden" name="cloud_name" />
                <ErrorMessage
                  name="cloud_name"
                  component="div"
                  className="error"
                />

                <Field type="hidden" name="cloud_url" />
                <ErrorMessage
                  name="cloud_url"
                  component="div"
                  className="error"
                />

                {!redirectUrl && accessibleResources.length > 0 && (
                  <SelectorFormField
                    name="cloud_id"
                    options={accessibleResources.map((resource) => ({
                      name: `${resource.name} - ${resource.url}`,
                      value: resource.id,
                    }))}
                    onSelect={(selectedValue) => {
                      const selectedResource = accessibleResources.find(
                        (resource) => resource.id === selectedValue
                      );
                      if (selectedResource) {
                        // One setValues call: sequential setFieldValue calls
                        // race the validator (formik#2266).
                        setValues((prevValues) => ({
                          ...prevValues,
                          cloud_id: selectedResource.id,
                          cloud_name: selectedResource.name,
                          cloud_url: selectedResource.url,
                        }));
                      }
                    }}
                  />
                )}
                <br />
                {!redirectUrl && (
                  <Button disabled={!isValid || isSubmitting} type="submit">
                    {isSubmitting
                      ? t("oauthFinalize.submitButton.pendingLabel")
                      : t("oauthFinalize.submitButton.label")}
                  </Button>
                )}
              </Form>
            )}
          </Formik>

          {redirectUrl && !isError && (
            <div className="mt-4">
              <p className="text-sm">
                {t.rich("oauthFinalize.continue.message", {
                  link: (chunks) => (
                    <a href={redirectUrl} className="text-blue-500 underline">
                      {chunks}
                    </a>
                  ),
                })}
              </p>
            </div>
          )}
        </CardSection>
      </div>
    </div>
  );
}
