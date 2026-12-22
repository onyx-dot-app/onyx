import { render, screen, waitFor } from "@tests/setup/test-utils";
import { Formik } from "formik";
import { SWR_KEYS } from "@/lib/swr-keys";
import { DEFAULT_SETTINGS } from "@/lib/settings/hooks";
import DocumentAccessField from "@/views/admin/connectors/AddConnectorPage/components/DocumentAccessField";
import {
  ConfigurableSources,
  ValidSources,
} from "@/lib/connectors/types/source";

jest.mock("@/lib/connectors/hooks", () => ({
  ...jest.requireActual("@/lib/connectors/hooks"),
  useConnectorGroupRestrictionsEnabled: () => false,
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: true,
    isScopedManager: false,
  }),
}));
jest.mock(
  "@/views/admin/connectors/AddConnectorPage/components/AutoSyncOptions",
  () => ({
    __esModule: true,
    default: () => null,
  })
);
jest.mock("@/lib/connectors/components/GroupShareList", () => ({
  __esModule: true,
  default: () => null,
}));

// During a deploy an API server of the older version still answers with the
// plan that became Enterprise. The form must not fall back to public access.
it("defaults a permission-sync source to auto sync on the legacy paid tier", async () => {
  render(
    <Formik
      initialValues={{
        access_type: "public",
        groups: [],
        data_access_group_ids: [],
      }}
      onSubmit={() => {}}
    >
      {({ values }) => (
        <>
          <DocumentAccessField
            connector={ValidSources.GoogleDrive as ConfigurableSources}
          />
          <output data-testid="access-type">{values.access_type}</output>
        </>
      )}
    </Formik>,
    {
      swrConfig: {
        fallback: {
          [SWR_KEYS.settings]: {
            ...DEFAULT_SETTINGS,
            ee_features_enabled: false,
            tier: "business",
          },
        },
      },
    }
  );

  await waitFor(() =>
    expect(screen.getByTestId("access-type")).toHaveTextContent("sync")
  );
});
