import type { ValidSources } from "@/lib/connectors/types/source";
import { FileTypeCategory } from "@/lib/connectors/types/fileTypes";
import type {
  CredentialDisplayName,
  CredentialFieldOptions,
  CredentialFormVariant,
  CredentialMethodDescription,
  CredentialMethodLabel,
  CredentialSelectOption,
  CredentialSpec,
  CredentialSpecFields,
  CredentialTextKind,
  DefinedCredentialSpec,
  MethodsOf,
} from "@/lib/credentials/types";

/** Checks that each method only names fields the spec declares. */
function defineCredentialSpec<
  const TFields extends CredentialSpecFields,
  const TMethods extends MethodsOf<TFields> | undefined = undefined,
>(spec: {
  brandName: string;
  fields: TFields;
  methods?: TMethods;
  formVariants?: readonly CredentialFormVariant[];
}): DefinedCredentialSpec<TFields, TMethods> {
  // SAFETY: an omitted `methods` leaves TMethods at its `undefined` default.
  return { ...spec, methods: spec.methods as TMethods };
}

function textField<
  const TKind extends CredentialTextKind,
  const TOptions extends CredentialFieldOptions = {},
>(kind: TKind, displayName: CredentialDisplayName, options?: TOptions) {
  return Object.assign({ kind, displayName }, options);
}

function text<const TOptions extends CredentialFieldOptions = {}>(
  displayName: CredentialDisplayName,
  options?: TOptions
) {
  return textField("text", displayName, options);
}

function email<const TOptions extends CredentialFieldOptions = {}>(
  displayName: CredentialDisplayName,
  options?: TOptions
) {
  return textField("email", displayName, options);
}

function url<const TOptions extends CredentialFieldOptions = {}>(
  displayName: CredentialDisplayName,
  options?: TOptions
) {
  return textField("url", displayName, options);
}

function secret<const TOptions extends CredentialFieldOptions = {}>(
  displayName: CredentialDisplayName,
  options?: TOptions
) {
  return textField("secret", displayName, options);
}

function jsonFile<const TOptions extends CredentialFieldOptions = {}>(
  displayName: CredentialDisplayName,
  options?: TOptions
) {
  return textField("jsonFile", displayName, options);
}

function textArea<const TOptions extends CredentialFieldOptions = {}>(
  displayName: CredentialDisplayName,
  options?: TOptions
) {
  return textField("textArea", displayName, options);
}

function select<const TOptions extends CredentialFieldOptions = {}>(
  displayName: CredentialDisplayName,
  choices: readonly CredentialSelectOption[],
  options?: TOptions
) {
  return Object.assign(
    { kind: "select" as const, displayName, options: choices },
    options
  );
}

function toggle(displayName: CredentialDisplayName) {
  return { kind: "toggle", displayName } as const;
}

function checkbox<const TOptions extends CredentialFieldOptions = {}>(
  displayName: CredentialDisplayName,
  options?: TOptions
) {
  return Object.assign({ kind: "checkbox" as const, displayName }, options);
}

function file<const TOptions extends CredentialFieldOptions = {}>(
  displayName: CredentialDisplayName,
  fileType: FileTypeCategory,
  options?: TOptions
) {
  return Object.assign(
    { kind: "file" as const, displayName, fileType },
    options
  );
}

type MicrosoftAppFields<TPrefix extends string> = {
  [K in `${TPrefix}_client_id` | `${TPrefix}_directory_id`]: ReturnType<
    typeof text
  >;
} & {
  [K in
    | `${TPrefix}_client_secret`
    | `${TPrefix}_certificate_password`]: ReturnType<typeof secret>;
} & {
  [K in `${TPrefix}_private_key`]: ReturnType<typeof file>;
};

interface MicrosoftAppSpecOptions {
  brandName: string;
  fileType: FileTypeCategory;
  privateKeyDisplayName: CredentialDisplayName;
  certificateLabel: CredentialMethodLabel;
  descriptions?: {
    clientSecret: CredentialMethodDescription;
    certificate: CredentialMethodDescription;
  };
  /** A client secret cannot read permissions, so it hides Auto Sync. */
  clientSecretDisablesPermSync?: boolean;
}

/**
 * A Microsoft app registration (SharePoint, OneDrive, Outlook, Teams, Azure
 * Data Lake): a client id and directory id, plus either a client secret or a
 * PFX certificate. Keys take the source's prefix, like `sp_client_id`.
 */
function microsoftAppSpec<const TPrefix extends string>(
  prefix: TPrefix,
  options: MicrosoftAppSpecOptions
): DefinedCredentialSpec<
  MicrosoftAppFields<TPrefix>,
  MethodsOf<MicrosoftAppFields<TPrefix>>
> {
  const key = <TName extends string>(name: TName) =>
    `${prefix}_${name}` as const;
  // SAFETY: computed keys widen to `string`; these are exactly the keys of
  // MicrosoftAppFields<TPrefix>.
  const fields = {
    [key("client_id")]: text("clientId"),
    [key("directory_id")]: text("directoryId"),
    [key("client_secret")]: secret("clientSecret"),
    [key("certificate_password")]: secret("certificatePassword"),
    [key("private_key")]: file(
      options.privateKeyDisplayName,
      options.fileType,
      { hint: { key: "pfxFile" } }
    ),
  } as MicrosoftAppFields<TPrefix>;

  return {
    brandName: options.brandName,
    fields,
    methods: [
      {
        value: "client_secret",
        label: "clientSecret",
        description: options.descriptions?.clientSecret,
        fields: [key("client_id"), key("directory_id"), key("client_secret")],
        disablePermSync: options.clientSecretDisablesPermSync,
      },
      {
        value: "certificate",
        label: options.certificateLabel,
        description: options.descriptions?.certificate,
        fields: [
          key("client_id"),
          key("directory_id"),
          key("certificate_password"),
          key("private_key"),
        ],
      },
    ],
  };
}

const AZURE_DATALAKE_APP_SPEC = microsoftAppSpec("adls", {
  brandName: "Azure Data Lake Storage",
  fileType: FileTypeCategory.SHAREPOINT_PFX_FILE,
  privateKeyDisplayName: "privateKey",
  certificateLabel: "certificateAuthentication",
  descriptions: {
    clientSecret: "azureDatalakeClientSecret",
    certificate: "azureDatalakeCertificate",
  },
});

/**
 * Azure Data Lake Storage: a Microsoft app registration, or a storage account
 * key. An account key opens one storage account only, so it names that account.
 */
const AZURE_DATALAKE_SPEC = defineCredentialSpec({
  brandName: AZURE_DATALAKE_APP_SPEC.brandName,
  fields: {
    ...AZURE_DATALAKE_APP_SPEC.fields,
    adls_account_name: text("storageAccountName"),
    adls_account_key: secret("accountKey", {
      hint: { key: "azureDatalakeAccountKey" },
    }),
  },
  methods: [
    ...AZURE_DATALAKE_APP_SPEC.methods,
    {
      value: "account_key",
      label: "accountKey",
      description: "azureDatalakeAccountKey",
      fields: ["adls_account_name", "adls_account_key"],
      // An account key cannot read role assignments or Entra groups.
      disablePermSync: true,
    },
  ],
});

// The directory fields of a Windows file share account. They serve
// permission sync only, so each is optional.
const SMB_DIRECTORY_FIELDS = [
  "ldap_host",
  "ldap_tls",
  "ldap_port",
  "ldap_ca_cert",
] as const;

/**
 * A Windows file share: a service account that signs in with NTLM or with
 * Kerberos. A stored account that names no method uses NTLM.
 */
const SMB_SPEC = defineCredentialSpec({
  brandName: "Windows File Share",
  fields: {
    smb_domain: text("accountDomain", {
      optional: true,
      hint: { key: "smbDomain" },
    }),
    smb_username: text("username"),
    smb_password: secret("password"),
    kerberos_realm: text("kerberosRealm", {
      hint: { key: "smbKerberosRealm" },
    }),
    kerberos_kdc: text("kerberosKdc", {
      optional: true,
      hint: { key: "smbKerberosKdc" },
    }),
    ldap_host: text("ldapHost", {
      optional: true,
      hint: { key: "smbLdapHost" },
    }),
    ldap_tls: select(
      "ldapTls",
      [
        { value: "ldaps", label: "ldaps" },
        { value: "starttls", label: "startTls" },
      ],
      { optional: true, hint: { key: "smbLdapTls" }, defaultValue: "ldaps" }
    ),
    ldap_port: text("ldapPort", {
      optional: true,
      hint: { key: "smbLdapPort" },
    }),
    ldap_ca_cert: textArea("ldapCaCert", {
      optional: true,
      hint: { key: "smbLdapCaCert" },
    }),
  },
  methods: [
    {
      value: "ntlm",
      label: "ntlm",
      fields: [
        "smb_domain",
        "smb_username",
        "smb_password",
        ...SMB_DIRECTORY_FIELDS,
      ],
    },
    {
      value: "kerberos",
      label: "kerberos",
      // No domain: the realm names it.
      fields: [
        "smb_username",
        "smb_password",
        "kerberos_realm",
        "kerberos_kdc",
        ...SMB_DIRECTORY_FIELDS,
      ],
    },
  ],
});

/**
 * A Google account (Gmail, Google Drive): a service account typed in, or an
 * OAuth sign-in, which saves the account itself.
 */
const GOOGLE_ACCOUNT_SPEC = defineCredentialSpec({
  brandName: "Google",
  fields: {
    google_primary_admin: email("primaryAdminEmail"),
    google_service_account_key: jsonFile("serviceAccountKey", {
      hint: { key: "googleServiceAccountKey" },
    }),
  },
  methods: [
    {
      value: "uploaded",
      label: "serviceAccount",
      fields: ["google_primary_admin", "google_service_account_key"],
    },
    { value: "oauth", label: "oauth", fields: [], ownSetup: true },
  ],
});

/**
 * The credential each source asks for. Field keys are the exact
 * `credential_json` keys the backend reads. A source with no credential, or
 * one whose credential is set up elsewhere, maps to `null`.
 */
export const CREDENTIAL_SPECS = {
  github: defineCredentialSpec({
    brandName: "GitHub",
    fields: {
      github_access_token: secret("apiToken"),
      github_base_url: url("enterpriseServerUrl", {
        optional: true,
        hint: { key: "githubBaseUrl" },
        realm: true,
        defaultValue: "https://github.com",
      }),
    },
  }),
  gitlab: defineCredentialSpec({
    brandName: "GitLab",
    fields: {
      gitlab_url: url("url", { realm: true }),
      gitlab_access_token: secret("apiToken"),
    },
  }),
  lumapps: defineCredentialSpec({
    brandName: "LumApps",
    fields: {
      lumapps_application_id: text("applicationId"),
      lumapps_api_key: secret("apiToken"),
      lumapps_service_user: email("serviceUserEmail", {
        hint: { key: "lumappsServiceUser" },
      }),
    },
  }),
  youtrack: defineCredentialSpec({
    brandName: "YouTrack",
    fields: {
      youtrack_token: secret("apiToken", { hint: { key: "youtrackToken" } }),
    },
  }),
  servicenow: defineCredentialSpec({
    brandName: "ServiceNow",
    fields: {
      servicenow_username: text("username"),
      servicenow_password: secret("password"),
      servicenow_client_id: text("clientId"),
      servicenow_client_secret: secret("clientSecret"),
    },
    methods: [
      {
        value: "basic",
        label: "basicAuth",
        description: "servicenowBasic",
        fields: ["servicenow_username", "servicenow_password"],
      },
      {
        value: "oauth_client_credentials",
        label: "oauthClient",
        description: "servicenowOAuthClient",
        fields: ["servicenow_client_id", "servicenow_client_secret"],
      },
    ],
  }),
  bitbucket: defineCredentialSpec({
    brandName: "Bitbucket",
    fields: {
      bitbucket_email: email("accountEmail"),
      bitbucket_api_token: secret("apiToken"),
    },
  }),
  slack: defineCredentialSpec({
    brandName: "Slack",
    fields: {
      slack_bot_token: secret("botToken"),
      slack_admin_token: secret("orgAdminToken", {
        hint: { key: "slackOrgAdminToken" },
      }),
    },
    methods: [
      {
        value: "bot_token",
        label: "botToken",
        description: "slackBotToken",
        fields: ["slack_bot_token"],
      },
      {
        // Slack Enterprise Grid only: the admin token adds the bot to every
        // private channel in scope.
        value: "org_admin",
        label: "botAndOrgAdminTokens",
        description: "slackOrgAdmin",
        showDescription: true,
        fields: ["slack_bot_token", "slack_admin_token"],
      },
    ],
  }),
  bookstack: defineCredentialSpec({
    brandName: "Bookstack",
    fields: {
      bookstack_base_url: url("baseUrl", { realm: true }),
      bookstack_api_token_id: text("apiTokenId"),
      bookstack_api_token_secret: secret("apiTokenSecret"),
    },
  }),
  outline: defineCredentialSpec({
    brandName: "Outline",
    fields: {
      outline_base_url: url("baseUrl", {
        hint: { key: "outlineBaseUrl" },
        realm: true,
      }),
      outline_api_token: secret("apiToken"),
    },
  }),
  confluence: defineCredentialSpec({
    brandName: "Confluence",
    fields: {
      confluence_username: email("accountEmail"),
      confluence_access_token: secret("apiToken"),
    },
    formVariants: [
      {
        when: { is_cloud: false },
        fields: {
          confluence_access_token: secret("personalAccessToken", {
            hint: { key: "confluencePersonalAccessToken" },
          }),
        },
      },
    ],
  }),
  jira: defineCredentialSpec({
    brandName: "Jira",
    fields: {
      jira_user_email: email("accountEmail", {
        optional: true,
        hint: { key: "jiraUserEmail" },
      }),
      jira_api_token: secret("apiToken"),
    },
  }),
  productboard: defineCredentialSpec({
    brandName: "Productboard",
    fields: { productboard_access_token: secret("apiToken") },
  }),
  slab: defineCredentialSpec({
    brandName: "Slab",
    fields: { slab_bot_token: secret("botToken") },
  }),
  coda: defineCredentialSpec({
    brandName: "Coda",
    fields: { coda_bearer_token: secret("apiToken") },
  }),
  notion: defineCredentialSpec({
    brandName: "Notion",
    fields: { notion_integration_token: secret("integrationToken") },
  }),
  guru: defineCredentialSpec({
    brandName: "Guru",
    fields: {
      guru_user: email("accountEmail"),
      guru_user_token: secret("apiToken"),
    },
  }),
  gong: defineCredentialSpec({
    brandName: "Gong",
    fields: {
      gong_access_key: text("accessKey"),
      gong_access_key_secret: secret("accessKeySecret"),
      gong_base_url: url("apiBaseUrl", {
        optional: true,
        hint: { key: "gongBaseUrl" },
        realm: true,
        defaultValue: "https://api.gong.io",
      }),
    },
  }),
  zulip: defineCredentialSpec({
    brandName: "Zulip",
    fields: { zuliprc_content: secret("zuliprcContent") },
  }),
  linear: defineCredentialSpec({
    brandName: "Linear",
    fields: { linear_api_key: secret("apiToken") },
  }),
  dealcloud: defineCredentialSpec({
    brandName: "DealCloud",
    fields: {
      dealcloud_client_id: text("clientId"),
      dealcloud_api_key: secret("apiKey", {
        hint: { key: "dealcloudApiKey" },
      }),
    },
  }),
  hubspot: defineCredentialSpec({
    brandName: "HubSpot",
    fields: { hubspot_access_token: secret("apiToken") },
  }),
  document360: defineCredentialSpec({
    brandName: "Document360",
    fields: {
      portal_id: text("portalId"),
      document360_api_token: secret("apiToken"),
    },
  }),
  loopio: defineCredentialSpec({
    brandName: "Loopio",
    fields: {
      loopio_subdomain: text("subdomain", {
        realm: true,
        realmHostSuffix: ".loopio.com",
      }),
      loopio_client_id: text("clientId"),
      loopio_client_token: secret("clientToken"),
    },
  }),
  box: defineCredentialSpec({
    brandName: "Box",
    fields: {
      box_client_id: text("clientId"),
      box_client_secret: secret("clientSecret"),
      box_enterprise_id: text("enterpriseId"),
      box_user_email: email("userEmail", {
        optional: true,
        hint: { key: "boxUserEmail" },
      }),
    },
  }),
  dropbox: defineCredentialSpec({
    brandName: "Dropbox",
    fields: { dropbox_access_token: secret("apiToken") },
  }),
  salesforce: defineCredentialSpec({
    brandName: "Salesforce",
    fields: {
      sf_username: text("username"),
      sf_password: secret("password"),
      sf_security_token: secret("securityToken"),
      is_sandbox: toggle("isSandbox"),
    },
  }),
  sharepoint: microsoftAppSpec("sp", {
    brandName: "SharePoint",
    fileType: FileTypeCategory.SHAREPOINT_PFX_FILE,
    privateKeyDisplayName: "privateKey",
    certificateLabel: "certificateAuthentication",
    descriptions: {
      clientSecret: "sharepointClientSecret",
      certificate: "sharepointCertificate",
    },
    clientSecretDisablesPermSync: true,
  }),
  onedrive: microsoftAppSpec("onedrive", {
    brandName: "OneDrive",
    fileType: FileTypeCategory.ONEDRIVE_PFX_FILE,
    privateKeyDisplayName: "certificate",
    certificateLabel: "certificate",
  }),
  asana: defineCredentialSpec({
    brandName: "Asana",
    fields: { asana_api_token_secret: secret("apiToken") },
  }),
  teams: microsoftAppSpec("teams", {
    brandName: "Microsoft Teams",
    fileType: FileTypeCategory.SHAREPOINT_PFX_FILE,
    privateKeyDisplayName: "privateKey",
    certificateLabel: "certificateAuthentication",
    descriptions: {
      clientSecret: "teamsClientSecret",
      certificate: "teamsCertificate",
    },
  }),
  outlook: microsoftAppSpec("outlook", {
    brandName: "Microsoft Outlook",
    fileType: FileTypeCategory.SHAREPOINT_PFX_FILE,
    privateKeyDisplayName: "privateKey",
    certificateLabel: "certificateAuthentication",
    descriptions: {
      clientSecret: "outlookClientSecret",
      certificate: "outlookCertificate",
    },
  }),
  azure_datalake: AZURE_DATALAKE_SPEC,
  smb: SMB_SPEC,
  zendesk: defineCredentialSpec({
    brandName: "Zendesk",
    fields: {
      zendesk_subdomain: text("subdomain", {
        realm: true,
        realmHostSuffix: ".zendesk.com",
      }),
      zendesk_client_id: text("clientId"),
      zendesk_client_secret: secret("clientSecret"),
      zendesk_email: email("accountEmail"),
      zendesk_token: secret("apiToken"),
    },
    methods: [
      {
        value: "oauth_client",
        label: "oauthClient",
        description: "zendeskOAuthClient",
        fields: [
          "zendesk_subdomain",
          "zendesk_client_id",
          "zendesk_client_secret",
        ],
      },
      {
        value: "api_token",
        label: "apiToken",
        description: "zendeskApiToken",
        fields: ["zendesk_subdomain", "zendesk_email", "zendesk_token"],
      },
    ],
  }),
  discourse: defineCredentialSpec({
    brandName: "Discourse",
    fields: {
      discourse_api_key: secret("apiToken"),
      discourse_api_username: text("apiUsername"),
    },
  }),
  axero: defineCredentialSpec({
    brandName: "Axero",
    fields: {
      base_url: url("baseUrl", { realm: true }),
      axero_api_token: secret("apiToken"),
    },
  }),
  clickup: defineCredentialSpec({
    brandName: "ClickUp",
    fields: {
      clickup_api_token: secret("apiToken"),
      clickup_team_id: text("teamId"),
    },
  }),
  s3: defineCredentialSpec({
    brandName: "AWS",
    fields: {
      aws_access_key_id: text("accessKeyId"),
      aws_secret_access_key: secret("secretAccessKey"),
      aws_role_arn: text("roleArn"),
    },
    methods: [
      {
        value: "access_key",
        label: "accessKeyAndSecret",
        fields: ["aws_access_key_id", "aws_secret_access_key"],
      },
      { value: "iam_role", label: "iamRole", fields: ["aws_role_arn"] },
      {
        value: "assume_role",
        label: "assumeRole",
        description: "s3AssumeRole",
        fields: [],
      },
    ],
  }),
  r2: defineCredentialSpec({
    brandName: "R2",
    fields: {
      account_id: text("accountId"),
      r2_access_key_id: text("accessKeyId"),
      r2_secret_access_key: secret("secretAccessKey"),
    },
  }),
  google_cloud_storage: defineCredentialSpec({
    brandName: "GCS",
    fields: {
      access_key_id: text("accessKeyId"),
      secret_access_key: secret("secretAccessKey"),
    },
  }),
  oci_storage: defineCredentialSpec({
    brandName: "OCI",
    fields: {
      namespace: text("namespace"),
      region: text("region"),
      access_key_id: text("accessKeyId"),
      secret_access_key: secret("secretAccessKey"),
    },
  }),
  freshdesk: defineCredentialSpec({
    brandName: "Freshdesk",
    fields: {
      freshdesk_domain: text("domain", {
        realm: true,
        realmHostSuffix: ".freshdesk.com",
      }),
      freshdesk_api_key: secret("apiToken"),
    },
  }),
  fireflies: defineCredentialSpec({
    brandName: "Fireflies",
    fields: { fireflies_api_key: secret("apiToken") },
  }),
  zoom: defineCredentialSpec({
    brandName: "Zoom",
    fields: {
      zoom_account_id: text("accountId"),
      zoom_client_id: text("clientId"),
      zoom_client_secret: secret("clientSecret"),
    },
  }),
  braintrust: defineCredentialSpec({
    brandName: "Braintrust",
    fields: { braintrust_api_key: secret("apiToken") },
  }),
  canvas: defineCredentialSpec({
    brandName: "Canvas",
    fields: { canvas_access_token: secret("apiToken") },
  }),
  egnyte: defineCredentialSpec({
    brandName: "Egnyte",
    fields: {
      domain: text("domain", { realm: true, realmHostSuffix: ".egnyte.com" }),
      access_token: secret("apiToken"),
    },
  }),
  airtable: defineCredentialSpec({
    brandName: "Airtable",
    fields: { airtable_access_token: secret("apiToken") },
  }),
  drupal_wiki: defineCredentialSpec({
    brandName: "Drupal Wiki",
    fields: { drupal_wiki_api_token: secret("apiToken") },
  }),
  xenforo: null,
  google_sites: null,
  file: null,
  user_file: null,
  chat_artifact: null, // Files published in chat - no credential
  craft_file: null, // User Library - managed through dedicated UI
  wikipedia: null,
  mediawiki: null,
  web: null,
  not_applicable: null,
  ingestion_api: null,
  federated_slack: null,
  discord: defineCredentialSpec({
    brandName: "Discord",
    fields: { discord_bot_token: secret("botToken") },
  }),
  google_drive: GOOGLE_ACCOUNT_SPEC,
  gmail: GOOGLE_ACCOUNT_SPEC,
  gitbook: defineCredentialSpec({
    brandName: "GitBook",
    fields: { gitbook_api_key: secret("apiToken") },
  }),
  highspot: defineCredentialSpec({
    brandName: "Highspot",
    fields: {
      highspot_url: url("url", { realm: true }),
      highspot_key: text("key"),
      highspot_secret: secret("secret"),
    },
  }),
  imap: defineCredentialSpec({
    brandName: "IMAP",
    fields: {
      imap_username: text("username"),
      imap_password: secret("password"),
    },
  }),
  testrail: defineCredentialSpec({
    brandName: "TestRail",
    fields: {
      testrail_base_url: url("baseUrl", {
        hint: { key: "testrailBaseUrl" },
        realm: true,
      }),
      testrail_username: email("accountEmail"),
      testrail_api_key: secret("apiToken"),
    },
  }),
} as const satisfies Record<ValidSources, CredentialSpec | null>;
