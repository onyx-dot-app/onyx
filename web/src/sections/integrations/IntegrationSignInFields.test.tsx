import { render, screen } from "@tests/setup/test-utils";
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
