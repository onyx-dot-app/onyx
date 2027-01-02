import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import CreateCredential from "@/lib/credentials/components/CreateCredential";
import { ValidSources } from "@/lib/connectors/types/source";

jest.mock("@/lib/credentials/svc", () => ({
  submitCredential: jest.fn(),
}));

const { submitCredential } = jest.requireMock("@/lib/credentials/svc");

function renderNotion() {
  render(
    <CreateCredential
      sourceType={ValidSources.Notion}
      accessType="public"
      refresh={jest.fn()}
      onSwitch={jest.fn().mockResolvedValue(undefined)}
    />
  );
}

describe("CreateCredential", () => {
  beforeEach(() => {
    submitCredential.mockResolvedValue({
      message: "ok",
      isSuccess: true,
      credential: { id: 1 },
    });
  });

  it("sends the account's display name", async () => {
    const user = setupUser();
    renderNotion();

    await user.type(screen.getByTestId("notion_integration_token"), "secret");
    await user.type(screen.getByLabelText(/Name/), "  Team workspace ");
    await user.click(screen.getByRole("button", { name: /Create/ }));

    await waitFor(() =>
      expect(submitCredential).toHaveBeenCalledWith(
        expect.objectContaining({
          name: "Team workspace",
          credential_json: { notion_integration_token: "secret" },
        })
      )
    );
  });

  it("takes a file share account's directory fields, each with its hint", async () => {
    const user = setupUser();
    render(
      <CreateCredential
        sourceType={ValidSources.Smb}
        accessType="sync"
        refresh={jest.fn()}
        onSwitch={jest.fn().mockResolvedValue(undefined)}
      />
    );

    // The select shows the backend's default while the field is empty.
    expect(screen.getByTestId("ldap_tls")).toHaveValue("LDAPS");
    expect(
      screen.getByText(/The DNS name of a domain controller/)
    ).toBeInTheDocument();

    await user.type(screen.getByTestId("smb_username"), "svc-onyx");
    await user.type(screen.getByTestId("smb_password"), "secret");
    await user.type(screen.getByTestId("ldap_host"), "dc01.corp.example.com");
    await user.type(screen.getByTestId("ldap_ca_cert"), "line one\nline two");
    await user.click(screen.getByRole("button", { name: /Create/ }));

    await waitFor(() => expect(submitCredential).toHaveBeenCalled());
    expect(submitCredential.mock.calls[0][0].credential_json).toMatchObject({
      smb_username: "svc-onyx",
      smb_password: "secret",
      ldap_host: "dc01.corp.example.com",
      ldap_ca_cert: "line one\nline two",
    });
  });

  it("says that the Slack Org Admin method is for Enterprise Grid only", async () => {
    const user = setupUser();
    render(
      <CreateCredential
        sourceType={ValidSources.Slack}
        accessType="sync"
        refresh={jest.fn()}
        onSwitch={jest.fn().mockResolvedValue(undefined)}
      />
    );

    expect(
      screen.queryByText(/Slack Enterprise Grid only/)
    ).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("tab", { name: "Bot and Org Admin Tokens" })
    );

    expect(screen.getByText(/Slack Enterprise Grid only/)).toBeInTheDocument();
    expect(
      screen.getByText(/installed on the whole Enterprise Grid org/)
    ).toBeInTheDocument();
  });

  it("leaves a blank name out", async () => {
    const user = setupUser();
    renderNotion();

    await user.type(screen.getByTestId("notion_integration_token"), "secret");
    await user.click(screen.getByRole("button", { name: /Create/ }));

    await waitFor(() => expect(submitCredential).toHaveBeenCalled());
    expect(submitCredential.mock.calls[0][0]).not.toHaveProperty("name");
  });

  function renderJsm() {
    render(
      <CreateCredential
        sourceType={ValidSources.JiraServiceManagement}
        accessType="public"
        refresh={jest.fn()}
        onSwitch={jest.fn().mockResolvedValue(undefined)}
      />
    );
  }

  it("blocks a JSM submission without an API token", async () => {
    const user = setupUser();
    renderJsm();
    await user.type(screen.getByTestId("jira_user_email"), "agent@example.com");
    const create = screen.getByRole("button", { name: /Create/ });
    await waitFor(() => expect(create).toBeDisabled());
  });

  it("submits a complete JSM credential", async () => {
    const user = setupUser();
    renderJsm();
    await user.type(screen.getByTestId("jira_user_email"), "agent@example.com");
    await user.type(screen.getByTestId("jira_api_token"), "secret-token");
    await user.click(screen.getByRole("button", { name: /Create/ }));

    await waitFor(() =>
      expect(submitCredential).toHaveBeenCalledWith(
        expect.objectContaining({
          credential_json: {
            jira_user_email: "agent@example.com",
            jira_api_token: "secret-token",
          },
        })
      )
    );
  });
});
