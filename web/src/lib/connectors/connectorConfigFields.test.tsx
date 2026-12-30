import { PointerEventsCheckLevel } from "@testing-library/user-event";
import { render, screen, setupUser, within } from "@tests/setup/test-utils";
import { Form, Formik } from "formik";
import ConnectorConfigFields, {
  visibleConnectorFields,
} from "@/views/admin/connectors/AddConnectorPage/form/ConnectorConfigFields";
import {
  connectorConfigs,
  useConnectorConfiguration,
} from "@/lib/connectors/connectors";
import {
  createConnectorInitialValues,
  createConnectorValidationSchema,
  splitCredentialBoundFields,
} from "@/lib/connectors/utils";
import CredentialBoundFields from "@/views/admin/connectors/AddConnectorPage/form/CredentialBoundFields";
import type { ConfigurableSources } from "@/lib/connectors/types/source";
import { ValidSources } from "@/lib/connectors/types/source";
import type { Credential } from "@/lib/credentials/types";
import { usePlaygroundRestrictions } from "@/lib/playground/hooks";
import { PlaygroundRestrictedFeature } from "@/lib/playground/types";

// Field descriptions render as Opal markdown. Under Jest, react-markdown's
// default export loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));

jest.mock("@/lib/playground/hooks", () => ({
  ...jest.requireActual("@/lib/playground/hooks"),
  usePlaygroundRestrictions: jest.fn(() => new Set()),
}));

const mockRestrictions = usePlaygroundRestrictions as jest.MockedFunction<
  typeof usePlaygroundRestrictions
>;

const mockDeployment = { cloud: false };
jest.mock("@/lib/constants", () => ({
  ...jest.requireActual("@/lib/constants"),
  get NEXT_PUBLIC_CLOUD_ENABLED() {
    return mockDeployment.cloud;
  },
}));

function credentialWith(json: Record<string, unknown>): Credential<unknown> {
  return { id: 1, credential_json: json } as unknown as Credential<unknown>;
}

function DriveFields({
  values,
  currentCredential,
}: {
  values: ReturnType<typeof createConnectorInitialValues>;
  currentCredential: Credential<unknown> | null;
}) {
  const config = useConnectorConfiguration(ValidSources.GoogleDrive);
  return (
    <ConnectorConfigFields
      config={config}
      values={values}
      connector={ValidSources.GoogleDrive}
      currentCredential={currentCredential}
      reportScope={
        currentCredential
          ? { credentialId: currentCredential.id, connectorId: null }
          : null
      }
    />
  );
}

function renderDriveFields(currentCredential: Credential<unknown> | null) {
  const values = createConnectorInitialValues(ValidSources.GoogleDrive);
  render(
    <Formik initialValues={values} onSubmit={() => {}}>
      <DriveFields values={values} currentCredential={currentCredential} />
    </Formik>
  );
}

test("an advanced field hides when its own visibleCondition fails", () => {
  renderDriveFields(credentialWith({ google_tokens: "oauth" }));

  expect(screen.queryByText("Specific User Emails")).not.toBeInTheDocument();
});

test("an advanced field shows when its visibleCondition passes", () => {
  renderDriveFields(credentialWith({ google_service_account_key: "key" }));

  expect(screen.getByText("Specific User Emails")).toBeInTheDocument();
});

function GmailFields({
  values,
  currentCredential,
}: {
  values: ReturnType<typeof createConnectorInitialValues>;
  currentCredential: Credential<unknown>;
}) {
  const config = useConnectorConfiguration(ValidSources.Gmail);
  return (
    <ConnectorConfigFields
      config={config}
      values={values}
      connector={ValidSources.Gmail}
      currentCredential={currentCredential}
      reportScope={{ credentialId: currentCredential.id, connectorId: null }}
    />
  );
}

function renderGmailFields(
  credentialJson: Record<string, unknown>,
  groups: string[] = []
) {
  const values = {
    ...createConnectorInitialValues(ValidSources.Gmail),
    collaborative_inbox_groups: groups,
  };
  render(
    <Formik initialValues={values} onSubmit={() => {}}>
      <GmailFields
        values={values}
        currentCredential={credentialWith(credentialJson)}
      />
    </Formik>
  );
}

test("Gmail shows the Collaborative Inbox settings for a service account", () => {
  renderGmailFields({ google_service_account_key: "key" });

  expect(screen.getByText("Index Collaborative Inboxes")).toBeInTheDocument();
  expect(screen.getByText("Collaborative Inbox Groups")).toBeInTheDocument();
});

test("Gmail hides the Collaborative Inbox settings for an OAuth account", () => {
  renderGmailFields({ google_tokens: "oauth" });

  expect(
    screen.queryByText("Index Collaborative Inboxes")
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText("Collaborative Inbox Groups")
  ).not.toBeInTheDocument();
});

test("Gmail keeps a saved group list in view for an OAuth account", () => {
  renderGmailFields({ google_tokens: "oauth" }, ["support@example.com"]);

  expect(screen.getByText("Collaborative Inbox Groups")).toBeInTheDocument();
});

test("a file share shows its permission sync fields only with a synced access type", () => {
  const names = (accessType: string): string[] =>
    visibleConnectorFields(
      connectorConfigs.smb,
      { access_type: accessType },
      null
    ).map((field) => field.name);

  for (const accessType of ["public", "private"]) {
    expect(names(accessType)).not.toContain("share_permissions_confirmed");
    expect(names(accessType)).not.toContain("email_attribute");
  }
  expect(names("sync")).toEqual(
    expect.arrayContaining(["share_permissions_confirmed", "email_attribute"])
  );
});

function FileShareFields({
  values,
}: {
  values: ReturnType<typeof createConnectorInitialValues>;
}) {
  const config = useConnectorConfiguration(ValidSources.Smb);
  return (
    <ConnectorConfigFields
      config={config}
      values={values}
      connector={ValidSources.Smb}
      currentCredential={null}
      reportScope={null}
    />
  );
}

function SourceFields({ source }: { source: ConfigurableSources }) {
  const config = useConnectorConfiguration(source);
  return (
    <ConnectorConfigFields
      config={config}
      values={createConnectorInitialValues(source)}
      connector={source}
      currentCredential={null}
      reportScope={null}
    />
  );
}

/** Opens the select and returns its options, each with whether it is disabled. */
async function optionsOf(
  name: string
): Promise<{ title: string; disabled: boolean }[]> {
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  await user.click(screen.getByRole("combobox", { name }));
  const listbox = await screen.findByRole("listbox");
  return within(listbox)
    .getAllByRole("option")
    .map((option) => ({
      title: option.textContent ?? "",
      disabled: option.getAttribute("aria-disabled") === "true",
    }));
}

function renderWebFields() {
  render(
    <Formik
      initialValues={createConnectorInitialValues(ValidSources.Web)}
      onSubmit={() => {}}
    >
      <SourceFields source={ValidSources.Web} />
    </Formik>
  );
}

test("the web connector offers every scrape method off the playground", async () => {
  mockRestrictions.mockReturnValue(new Set());
  renderWebFields();

  expect(await optionsOf("Select an option")).toEqual([
    { title: "recursive", disabled: false },
    { title: "single", disabled: false },
    { title: "sitemap", disabled: false },
  ]);
});

test("the web connector disables the recursive crawl where the playground restricts it", async () => {
  mockRestrictions.mockReturnValue(
    new Set([PlaygroundRestrictedFeature.RECURSIVE_CRAWL])
  );
  renderWebFields();

  expect(await optionsOf("Select an option")).toEqual([
    { title: "recursive", disabled: true },
    { title: "single", disabled: false },
    { title: "sitemap", disabled: false },
  ]);
});

test("the disabled recursive crawl says why on hover", async () => {
  mockRestrictions.mockReturnValue(
    new Set([PlaygroundRestrictedFeature.RECURSIVE_CRAWL])
  );
  renderWebFields();
  const user = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  await user.click(screen.getByRole("combobox", { name: "Select an option" }));

  await user.hover(await screen.findByRole("option", { name: /recursive/ }));

  expect(
    (
      await screen.findAllByText(
        "Not available on the playground. Your own Onyx has it."
      )
    )[0]
  ).toBeInTheDocument();
});

test("a select stores the option's value and shows its translated name", () => {
  const values = createConnectorInitialValues(ValidSources.Smb);
  values.access_type = "sync";
  render(
    <Formik initialValues={values} onSubmit={() => {}}>
      <FileShareFields values={values} />
    </Formik>
  );

  expect(values.email_attribute).toBe("mail");
  expect(screen.getByRole("combobox")).toHaveValue(
    "mail, then userPrincipalName"
  );
});

function S3BoundFields({ values }: { values: Record<string, unknown> }) {
  const bound = splitCredentialBoundFields(
    ValidSources.S3,
    useConnectorConfiguration(ValidSources.S3)
  );
  return (
    <CredentialBoundFields
      fields={bound.values}
      advancedFields={bound.advancedValues}
      showAdvancedFields
      values={values}
      connector={ValidSources.S3}
      currentCredential={null}
    />
  );
}

function renderS3BoundFields(overrides: Record<string, unknown> = {}) {
  const values = {
    ...createConnectorInitialValues(ValidSources.S3),
    ...overrides,
  };
  render(
    <Formik initialValues={values} onSubmit={() => {}}>
      <S3BoundFields values={values} />
    </Formik>
  );
}

describe("the S3 endpoint fields above the account section", () => {
  afterEach(() => {
    mockDeployment.cloud = false;
  });

  test("self-hosted shows the endpoint URL, without the style switch", () => {
    renderS3BoundFields();

    expect(screen.getByText("Endpoint URL")).toBeInTheDocument();
    expect(screen.queryByText("Virtual-Hosted Style")).not.toBeInTheDocument();
  });

  test("the style switch shows once the endpoint URL has a value", () => {
    renderS3BoundFields({ endpoint_url: "https://s3.example.com" });

    expect(screen.getByText("Virtual-Hosted Style")).toBeInTheDocument();
  });

  test("Onyx Cloud hides the endpoint URL and keeps the region", () => {
    mockDeployment.cloud = true;
    renderS3BoundFields();

    expect(screen.queryByText("Endpoint URL")).not.toBeInTheDocument();
    expect(screen.getByText("Region")).toBeInTheDocument();
  });
});

test("Jira Service Management requires a project key before submission", async () => {
  const source = ValidSources.JiraServiceManagement;
  const user = setupUser();
  const submit = jest.fn();
  render(
    <Formik
      initialValues={createConnectorInitialValues(source)}
      validationSchema={createConnectorValidationSchema(source)}
      onSubmit={submit}
    >
      <Form>
        <SourceFields source={source} />
        <button type="submit">Submit configuration</button>
      </Form>
    </Formik>
  );
  const site = "https://example.atlassian.net";
  await user.type(
    screen.getByPlaceholderText("https://your-domain.atlassian.net"),
    site
  );
  const save = screen.getByRole("button", { name: "Submit configuration" });
  await user.click(save);
  expect(submit).not.toHaveBeenCalled();
  await user.type(screen.getByRole("textbox", { name: /project key/i }), "DEV");
  await user.click(save);
  expect(submit).toHaveBeenCalledWith(
    expect.objectContaining({ jira_base_url: site, project_key: "DEV" }),
    expect.anything()
  );
});
