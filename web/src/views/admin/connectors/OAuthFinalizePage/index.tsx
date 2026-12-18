"use client";

import { usePathname, useSearchParams } from "@opal/navigation";
import { useEffect, useState } from "react";
import { getSourceMetadata, isValidSource } from "@/lib/connectors/utils";
import { SettingsLayouts } from "@opal/layouts";
import { Button, Text } from "@opal/components";
import { ConfluenceAccessibleResource } from "@/lib/types";
import { ValidSources } from "@/lib/connectors/types/source";
import CardSection from "@/components/admin/CardSection";
import {
  handleOAuthConfluenceFinalize,
  handleOAuthPrepareFinalization,
} from "@/lib/oauth_utils";
import { SelectorFormField } from "@/components/Field";
import { ErrorMessage, Field, Form, Formik, useFormikContext } from "formik";
import * as Yup from "yup";
import { SvgKey } from "@opal/icons";
import { useTranslations } from "next-intl";
// Helper component to keep the effect logic clean:
function UpdateCloudURLOnCloudIdChange({
  accessibleResources,
}: {
  accessibleResources: ConfluenceAccessibleResource[];
}) {
  const { values, setValues, setFieldValue } = useFormikContext<{
    cloud_id: string;
    cloud_name: string;
    cloud_url: string;
  }>();

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- updates the selected site's metadata when the OAuth resource list changes
  useEffect(() => {
    if (values.cloud_id) {
      const selectedResource = accessibleResources.find(
        (resource) => resource.id === values.cloud_id
      );
      if (selectedResource) {
        // Update multiple fields together ... somehow setting them in sequence
        // doesn't work with the validator
        // it may also be possible to await each setFieldValue call.
        // https://github.com/jaredpalmer/formik/issues/2266
        setValues((prevValues) => ({
          ...prevValues,
          cloud_name: selectedResource.name,
          cloud_url: selectedResource.url,
        }));
      }
    }
  }, [values.cloud_id, accessibleResources, setFieldValue]);

  return null;
}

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
  const [isSubmitted, setIsSubmitted] = useState(false);
  const [pageTitle, setPageTitle] = useState(t("oauthFinalize.page.title"));

  const [accessibleResources, setAccessibleResources] = useState<
    ConfluenceAccessibleResource[]
  >([]);

  const credentialParam = searchParams.get("credential");
  const credential = credentialParam ? parseInt(credentialParam, 10) : NaN;
  const connector = pathname.split("/")[3];

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sends the OAuth finalize request for the credential and connector in the URL on load
  useEffect(() => {
    const onFirstLoad = async () => {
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
      setIsError(false);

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

                setIsSubmitted(true);
              } catch (error) {
                console.error(error);
                setStatusMessage(t("oauthFinalize.submitError.title"));
                setStatusDetails(t("oauthFinalize.submitError.description"));
                setIsError(true);
                formikHelpers.setSubmitting(false);
              }
            }}
          >
            {({ isSubmitting, isValid, setFieldValue }) => (
              <Form>
                <UpdateCloudURLOnCloudIdChange
                  accessibleResources={accessibleResources}
                />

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
                        setFieldValue("cloud_id", selectedResource.id);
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
