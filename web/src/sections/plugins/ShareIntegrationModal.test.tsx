import { PointerEventsCheckLevel } from "@testing-library/user-event";
import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import ShareIntegrationModal from "@/sections/plugins/ShareIntegrationModal";
import messages from "@/i18n/messages/en.json";
import {
  makeDetail,
  mockFetch,
  requestBody,
} from "@tests/setup/integrationTestUtils";

const URL_DETAIL = "/api/admin/integrations/1";

jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: true,
    isScopedManager: false,
  }),
}));

afterEach(() => jest.restoreAllMocks());

test("a refreshed availability that the admin did not pick is not saved back", async () => {
  const fetchMock = mockFetch({
    [`PUT ${URL_DETAIL}/group-settings`]: makeDetail(),
    "/api/manage/user-groups/minimal": [],
  });
  const organization = makeDetail({
    group_settings: [
      { group_id: 3, group_name: "Sales", installation_policy: "REQUIRED" },
    ],
  });
  const integration = {
    id: 1,
    name: "Linear",
    auth_mode: "individual",
  } as const;
  const u = setupUser({ pointerEventsCheck: PointerEventsCheckLevel.Never });
  const { rerender } = render(
    <ShareIntegrationModal
      integration={integration}
      organization={organization}
      onClose={() => {}}
      onSaved={() => {}}
    />
  );
  // Another admin turns the integration off while the dialog is open.
  rerender(
    <ShareIntegrationModal
      integration={integration}
      organization={{ ...organization, enabled: false }}
      onClose={() => {}}
      onSaved={() => {}}
    />
  );
  const dialog = within(await screen.findByRole("dialog"));
  expect(
    dialog.getByRole("combobox", { name: "Install setting of Linear" })
  ).toHaveValue(messages.admin.integrations.status.off);

  await u.click(dialog.getByRole("button", { name: /Remove Sales/ }));
  await u.click(
    dialog.getByRole("button", {
      name: messages.integrations.share.submit.label,
    })
  );

  await waitFor(() =>
    expect(
      requestBody(fetchMock, "PUT", `${URL_DETAIL}/group-settings`)
    ).toEqual({ group_settings: [{ group_id: 3, installation_policy: null }] })
  );
  expect(
    fetchMock.mock.calls.some(
      ([input, init]) =>
        (init?.method === "PATCH" && String(input).endsWith(URL_DETAIL)) ||
        String(input).endsWith("/installation-policy")
    )
  ).toBe(false);
});
