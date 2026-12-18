import { useFormikContext } from "formik";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import { Button, InputTypeIn } from "@opal/components";
import { AddConnectorForm } from "@/views/admin/connectors/AddConnectorPage/components/AddConnectorWrapper";
import DocumentAccessField from "@/views/admin/connectors/AddConnectorPage/components/DocumentAccessField";
import type {
  CredentialValues,
  SimilarCredential,
} from "@/lib/credentials/types";
import {
  type ConfigurableSources,
  ValidSources,
} from "@/lib/connectors/types/source";

jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({ isScopedManager: false }),
}));
jest.mock("@/lib/tiers/hooks", () => ({
  ...jest.requireActual("@/lib/tiers/hooks"),
  useTierAtLeast: () => true,
}));
jest.mock("@/lib/playground/hooks", () => ({
  ...jest.requireActual("@/lib/playground/hooks"),
  usePlaygroundCaps: () => ({ caps: {}, isLoading: false }),
  refreshPlaygroundCaps: jest.fn(),
}));
jest.mock("@/lib/credentials/hooks", () => ({
  ...jest.requireActual("@/lib/credentials/hooks"),
  useCredentialLoad: () => ({ isLoading: false, error: undefined }),
  useCredentialSetup: () => ({
    displayName: "SharePoint",
    credentials: [mockAccount],
    methods: [],
    close: jest.fn(),
    refresh: jest.fn(),
  }),
  useCredentialCheckReports: () => ({ reportFor: () => undefined }),
  useResetSavedDraftCredential: () => undefined,
  useSavedDraftCredential: () => ({ savedDraft: null }),
}));
jest.mock("@/lib/connectors/hooks", () => ({
  ...jest.requireActual("@/lib/connectors/hooks"),
  useConnectorGroupRestrictionsEnabled: () => false,
}));
jest.mock("@/lib/connectors/checks/hooks", () => ({
  useConnectorChecks: () => ({
    createReady: true,
    results: [],
    plan: null,
    runCheck: jest.fn(),
  }),
  useResetConnectorChecks: () => undefined,
}));
jest.mock(
  "@/views/admin/connectors/AddConnectorPage/form/BoundFieldsGate",
  () => ({
    BoundFieldsGate: () => null,
  })
);

const mockAccount: SimilarCredential = {
  id: 7,
  name: "Commercial cloud app",
  source: ValidSources.Sharepoint,
  // A client secret cannot read permissions, so Auto Sync is off.
  credential_json: {
    authentication_method: "client_secret",
    authority_host: "https://login.microsoftonline.com",
  },
  admin_public: true,
  groups: [],
  user_id: "owner",
  user_email: "owner@example.com",
  user_personal_name: null,
  time_created: "2026-10-01T00:00:00Z",
  time_updated: "2026-10-01T00:00:00Z",
  usable: true,
  refusal_reason: null,
  usages: [],
};

jest.mock(
  "@/views/admin/connectors/AddConnectorPage/components/AuthenticationAccountCard",
  () => ({
    __esModule: true,
    default: ({ onSelect }: { onSelect: () => void }) => (
      <Button onClick={onSelect}>Pick account</Button>
    ),
  })
);
jest.mock(
  "@/views/admin/connectors/AddConnectorPage/components/CredentialChecksCard",
  () => ({
    __esModule: true,
    default: () => null,
  })
);
jest.mock(
  "@/views/admin/connectors/AddConnectorPage/form/CredentialBoundFields",
  () => ({
    __esModule: true,
    default: function BoundFields({
      onFieldBlur,
    }: {
      onFieldBlur?: () => void;
    }) {
      const { values, setFieldValue } =
        useFormikContext<Record<string, unknown>>();
      const value = values["authority_host"];
      return (
        <InputTypeIn
          aria-label="Authority host"
          value={typeof value === "string" ? value : ""}
          onChange={(event) =>
            void setFieldValue("authority_host", event.target.value)
          }
          onBlur={onFieldBlur}
        />
      );
    },
  })
);
jest.mock(
  "@/views/admin/connectors/AddConnectorPage/sections/ConnectorSettingsSection",
  () => ({
    __esModule: true,
    default: function AccessType({
      connector,
      currentCredential,
    }: {
      connector: ConfigurableSources;
      currentCredential: CredentialValues | null;
    }) {
      const { values } = useFormikContext<{ access_type: string }>();
      return (
        <>
          <DocumentAccessField
            connector={connector}
            currentCredential={currentCredential}
          />
          <output aria-label="Access type">{values.access_type}</output>
        </>
      );
    },
  })
);
jest.mock(
  "@/views/admin/connectors/AddConnectorPage/sections/ConnectorContentSection",
  () => ({ __esModule: true, default: () => null })
);
jest.mock(
  "@/views/admin/connectors/AddConnectorPage/sections/ScheduleSection",
  () => ({ __esModule: true, default: () => null })
);

test("a bound-field edit that drops the picked account moves the access type back to Auto Sync", async () => {
  const user = setupUser();
  render(<AddConnectorForm connector={ValidSources.Sharepoint} />);
  const accessType = await screen.findByRole("status", {
    name: "Access type",
  });
  expect(accessType).toHaveTextContent("sync");

  await user.click(screen.getByRole("button", { name: "Pick account" }));
  expect(accessType).toHaveTextContent("public");

  const host = screen.getByRole("textbox", { name: "Authority host" });
  await user.clear(host);
  await user.type(host, "https://login.microsoftonline.us");
  await user.tab();
  expect(accessType).toHaveTextContent("sync");
});
