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

test("a selected option with no fields opens no empty area under it", () => {
  const { container } = renderCard({ oauthClient: null });

  expect(
    screen.getByRole("radio", { name: "OAuth, each user signs in" })
  ).toHaveAttribute("aria-checked", "true");
  expect(container.querySelector('[data-open="true"]')).toBeNull();
});

test("a selected option with fields shows them under it", () => {
  const { container } = renderCard({
    oauthClient: <input aria-label="Client ID" />,
  });

  expect(screen.getByRole("textbox", { name: "Client ID" })).toBeVisible();
  expect(container.querySelector('[data-open="true"]')).not.toBeNull();
});
