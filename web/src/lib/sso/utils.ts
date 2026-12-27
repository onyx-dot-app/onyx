import type { useTranslations } from "next-intl";
import { SvgGlobe, SvgUserKey } from "@opal/icons";
import { SvgGoogle } from "@opal/logos";
import type { IconFunctionComponent } from "@opal/types";
import { SSOProviderType } from "@/lib/sso/types";

export type SSOTranslate = ReturnType<
  typeof useTranslations<"admin.ssoProviders">
>;
export type SSOMessageKey = Parameters<SSOTranslate>[0];

interface SSOProviderDetail {
  label: string;
  icon: IconFunctionComponent;
  descriptionKey: SSOMessageKey;
}

export const SSO_PROVIDER_DETAILS: Record<SSOProviderType, SSOProviderDetail> =
  {
    GOOGLE_OAUTH: {
      label: "Google",
      icon: SvgGoogle,
      descriptionKey: "providerTypes.googleOauth.description",
    },
    OIDC: {
      label: "OIDC",
      icon: SvgGlobe,
      descriptionKey: "providerTypes.oidc.description",
    },
    SAML: {
      label: "SAML",
      icon: SvgUserKey,
      descriptionKey: "providerTypes.saml.description",
    },
  };

// Provider types the create modal offers, in dropdown order.
export const CREATABLE_SSO_PROVIDER_TYPES: SSOProviderType[] = [
  "GOOGLE_OAUTH",
  "OIDC",
  "SAML",
];

export type SSOConfigFieldKind =
  | "text"
  | "textarea"
  | "password"
  | "switch"
  | "chips";

// One entry per admin-editable key in a provider type's backend config model.
// `name` must match the backend config field exactly, since values are sent
// as config.<name>. The user-facing text lives in "admin.ssoProviders".
export interface SSOConfigField {
  name: string;
  labelKey: SSOMessageKey;
  kind: SSOConfigFieldKind;
  descriptionKey: SSOMessageKey;
  optional?: boolean;
  placeholderKey?: SSOMessageKey;
}

const CLIENT_ID_FIELD: SSOConfigField = {
  name: "client_id",
  labelKey: "configFields.clientId.label",
  kind: "text",
  descriptionKey: "configFields.clientId.description",
  placeholderKey: "configFields.clientId.placeholder",
};
const CLIENT_SECRET_FIELD: SSOConfigField = {
  name: "client_secret",
  labelKey: "configFields.clientSecret.label",
  kind: "password",
  descriptionKey: "configFields.clientSecret.description",
  placeholderKey: "configFields.clientSecret.placeholder",
};
const PKCE_FIELD: SSOConfigField = {
  name: "pkce_enabled",
  labelKey: "configFields.pkceEnabled.label",
  kind: "switch",
  descriptionKey: "configFields.pkceEnabled.description",
};
const SCOPES_FIELD: SSOConfigField = {
  name: "scopes",
  labelKey: "configFields.scopes.label",
  kind: "chips",
  optional: true,
  descriptionKey: "configFields.scopes.description",
  placeholderKey: "configFields.scopes.placeholder",
};

export const CONFIG_FIELDS_BY_TYPE: Record<SSOProviderType, SSOConfigField[]> =
  {
    GOOGLE_OAUTH: [
      CLIENT_ID_FIELD,
      CLIENT_SECRET_FIELD,
      PKCE_FIELD,
      SCOPES_FIELD,
    ],
    OIDC: [
      CLIENT_ID_FIELD,
      CLIENT_SECRET_FIELD,
      {
        name: "openid_config_url",
        labelKey: "configFields.openidConfigUrl.label",
        kind: "text",
        descriptionKey: "configFields.openidConfigUrl.description",
        placeholderKey: "configFields.openidConfigUrl.placeholder",
      },
      {
        name: "require_verified_email",
        labelKey: "configFields.requireVerifiedEmail.label",
        kind: "switch",
        descriptionKey: "configFields.requireVerifiedEmail.description",
      },
      PKCE_FIELD,
      SCOPES_FIELD,
    ],
    SAML: [
      {
        name: "idp_entity_id",
        labelKey: "configFields.idpEntityId.label",
        kind: "text",
        descriptionKey: "configFields.idpEntityId.description",
        placeholderKey: "configFields.idpEntityId.placeholder",
      },
      {
        name: "idp_sso_url",
        labelKey: "configFields.idpSsoUrl.label",
        kind: "text",
        descriptionKey: "configFields.idpSsoUrl.description",
        placeholderKey: "configFields.idpSsoUrl.placeholder",
      },
      {
        name: "idp_x509_cert",
        labelKey: "configFields.idpX509Cert.label",
        kind: "textarea",
        descriptionKey: "configFields.idpX509Cert.description",
        placeholderKey: "configFields.idpX509Cert.placeholder",
      },
      {
        name: "sp_entity_id",
        labelKey: "configFields.spEntityId.label",
        kind: "text",
        descriptionKey: "configFields.spEntityId.description",
        placeholderKey: "configFields.spEntityId.placeholder",
      },
      {
        name: "sp_x509_cert",
        labelKey: "configFields.spX509Cert.label",
        kind: "textarea",
        descriptionKey: "configFields.spX509Cert.description",
        optional: true,
        placeholderKey: "configFields.spX509Cert.placeholder",
      },
      {
        name: "sp_private_key",
        labelKey: "configFields.spPrivateKey.label",
        kind: "password",
        descriptionKey: "configFields.spPrivateKey.description",
        optional: true,
        placeholderKey: "configFields.spPrivateKey.placeholder",
      },
      {
        name: "email_attribute",
        labelKey: "configFields.emailAttribute.label",
        kind: "text",
        descriptionKey: "configFields.emailAttribute.description",
        optional: true,
        placeholderKey: "configFields.emailAttribute.placeholder",
      },
    ],
  };

/**
 * The page that ends an admin's sign-in test. Mirrors SIGN_IN_TEST_RESULT_PATH
 * in backend/onyx/server/oidc_multi.py.
 */
export const SSO_SIGN_IN_TEST_PATH = "/auth/sso-test";

// Letters and digits of any script: the API accepts internationalized
// domains, such as `bücher.de`, and their `xn--` forms.
const EMAIL_DOMAIN_LABEL =
  "[\\p{L}\\p{N}]([\\p{L}\\p{N}\\p{M}-]{0,61}[\\p{L}\\p{N}\\p{M}])?";
const EMAIL_DOMAIN_PATTERN = new RegExp(
  `^(${EMAIL_DOMAIN_LABEL}\\.)+(\\p{L}[\\p{L}\\p{M}]{1,62}|xn--[a-z0-9-]{1,59})$`,
  "iu"
);

/** True for a well-formed mail domain, such as `onyx.app`. */
export function isValidEmailDomain(domain: string): boolean {
  return domain.length <= 253 && EMAIL_DOMAIN_PATTERN.test(domain);
}
