import { copy, render, screen, setupUser } from "@tests/setup/test-utils";
import IntegrationSignInCard from "@/sections/integrations/IntegrationSignInFields";
import {
  DEFAULT_SIGN_IN,
  type SignInDraft,
} from "@/sections/integrations/signIn";

jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: true,
    isScopedManager: false,
  }),
}));

const OAUTH_EACH_USER: SignInDraft = {
  ...DEFAULT_SIGN_IN,
  authMode: "individual",
  authMethod: "oauth2",
  providerMode: "discovery",
};

function renderCard(
  props: Partial<Parameters<typeof IntegrationSignInCard>[0]> = {}
) {
  return render(
    <IntegrationSignInCard
      draft={OAUTH_EACH_USER}
      onChange={jest.fn()}
      methods={["oauth2"]}
      shape="mcp_server"
      showErrors={false}
      disabled={false}
      requiresSignIn
      {...props}
    />
  );
}

test.each([
  ["no fields opens no empty area", null],
  ["fields shows them", <input key="id" aria-label="Client ID" />],
])("a selected option with %s under it", (_, oauthClient) => {
  const { container } = renderCard({ oauthClient });

  expect(
    screen.getByRole("radio", { name: "OAuth, each user signs in" })
  ).toHaveAttribute("aria-checked", "true");
  expect(container.querySelector('[data-open="true"]') !== null).toBe(
    oauthClient !== null
  );
  if (oauthClient)
    expect(screen.getByRole("textbox", { name: "Client ID" })).toBeVisible();
});

test("an entered client picks its client authentication", async () => {
  const onChange = jest.fn();
  const title = copy(
    "admin.integrations.signIn.oauth.clientAuthentication.title"
  );
  const { rerender } = renderCard();
  expect(screen.queryByRole("combobox", { name: title })).toBeNull();

  const manual: SignInDraft = { ...OAUTH_EACH_USER, providerMode: "manual" };
  rerender(
    <IntegrationSignInCard
      draft={manual}
      onChange={onChange}
      methods={["oauth2"]}
      shape="mcp_server"
      showErrors={false}
      disabled={false}
      requiresSignIn
    />
  );
  const u = setupUser();
  await u.click(screen.getByRole("combobox", { name: title }));
  await u.click(
    screen.getByRole("option", {
      name: copy("admin.integrations.signIn.oauth.clientAuthentication.basic"),
    })
  );

  expect(onChange).toHaveBeenLastCalledWith({
    ...manual,
    tokenEndpointAuthMethod: "client_secret_basic",
  });
});

test("client credentials show the client authentication", () => {
  renderCard({
    draft: {
      ...DEFAULT_SIGN_IN,
      authMode: "shared",
      authMethod: "client_credentials",
    },
    methods: ["client_credentials"],
  });

  expect(
    screen.getByRole("combobox", {
      name: copy("admin.integrations.signIn.oauth.clientAuthentication.title"),
    })
  ).toBeVisible();
});
