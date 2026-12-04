import { render, screen, setupUser } from "@tests/setup/test-utils";
import { Formik } from "formik";
import type { SelectOption } from "@opal/components";
import { useTierAtLeast, useTierLockedOptions } from "@/lib/tiers/hooks";
import DocumentAccessField, {
  resolveAccessType,
} from "@/views/admin/connectors/AddConnectorPage/components/DocumentAccessField";
import {
  ConfigurableSources,
  ValidSources,
} from "@/lib/connectors/types/source";

jest.mock("@/lib/connectors/hooks", () => ({
  ...jest.requireActual("@/lib/connectors/hooks"),
  useConnectorGroupRestrictionsEnabled: () => false,
}));

jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: jest.fn(),
}));
jest.mock("@/lib/tiers/hooks", () => ({
  ...jest.requireActual("@/lib/tiers/hooks"),
  useTierAtLeast: jest.fn(),
  useTierLockedOptions: jest.fn(),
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

const { usePermissionAuthority } = jest.requireMock("@/lib/permissions/hooks");
const mockedUseTierAtLeast = jest.mocked(useTierAtLeast);
const mockedUseTierLockedOptions = jest.mocked(useTierLockedOptions);
const { useTierLockedOptions: actualUseTierLockedOptions } =
  jest.requireActual<typeof import("@/lib/tiers/hooks")>("@/lib/tiers/hooks");

function renderForm(connector: ConfigurableSources) {
  return render(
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
          <DocumentAccessField connector={connector} />
          <output data-testid="access-type">{values.access_type}</output>
        </>
      )}
    </Formik>
  );
}

describe("DocumentAccessField", () => {
  beforeEach(() => {
    mockedUseTierAtLeast.mockReturnValue(true);
    mockedUseTierLockedOptions.mockImplementation(actualUseTierLockedOptions);
    usePermissionAuthority.mockReturnValue({
      isGlobalHolder: true,
      isScopedManager: false,
    });
  });

  it("leaves public alone for a user who is still offered it", () => {
    renderForm(ValidSources.Web as ConfigurableSources);

    expect(screen.getByTestId("access-type")).toHaveTextContent("public");
  });

  it("saves a picked access type", async () => {
    // The options are pickable, as on a Business deployment.
    mockedUseTierLockedOptions.mockReturnValue(
      (options: SelectOption[]): SelectOption[] => options
    );
    const user = setupUser();
    renderForm(ValidSources.Confluence as ConfigurableSources);

    await user.click(screen.getByRole("combobox"));
    await user.click(screen.getByRole("option", { name: /Specific Groups/ }));
    expect(screen.getByTestId("access-type")).toHaveTextContent("private");
  });

  it("lists the Business options locked under an upgrade link below Business", async () => {
    mockedUseTierAtLeast.mockReturnValue(false);
    const user = setupUser();
    renderForm(ValidSources.Confluence as ConfigurableSources);

    expect(screen.getByText("Business Plan")).toBeInTheDocument();
    await user.click(screen.getByRole("combobox"));

    // Every option shows, locked, with Everyone selected.
    const everyone = screen.getByRole("option", { name: /Everyone/ });
    expect(everyone).toHaveAttribute("aria-disabled", "true");
    expect(everyone).toHaveAttribute("aria-selected", "true");
    expect(
      screen.getByRole("option", { name: /Specific Groups/ })
    ).toHaveAttribute("aria-disabled", "true");
    expect(
      screen.getByRole("option", { name: /Upgrade Plan/ })
    ).toHaveAttribute("href", "/admin/billing");
    expect(screen.getByText("Available for Business Plan")).toBeInTheDocument();
    expect(screen.getByTestId("access-type")).toHaveTextContent("public");
  });
});

describe("resolveAccessType", () => {
  const context = {
    connector: ValidSources.Web as ConfigurableSources,
    businessTier: true,
    isScopedManager: false,
    credential: null,
    userChose: false,
  };

  it("leaves public alone for a user who is still offered it", () => {
    expect(resolveAccessType("public", context)).toBe("public");
  });

  it("moves a scoped manager off public, which they are not offered", () => {
    expect(
      resolveAccessType("public", { ...context, isScopedManager: true })
    ).toBe("private");
  });

  it("defaults to auto sync on a source that supports it", () => {
    expect(
      resolveAccessType("public", {
        ...context,
        connector: ValidSources.GoogleDrive as ConfigurableSources,
      })
    ).toBe("sync");
  });

  it("prefers auto sync over private on a source that supports it", () => {
    expect(
      resolveAccessType("public", {
        ...context,
        connector: ValidSources.GoogleDrive as ConfigurableSources,
        isScopedManager: true,
      })
    ).toBe("sync");
  });

  it("keeps a picked access type", () => {
    expect(
      resolveAccessType("private", {
        ...context,
        connector: ValidSources.Confluence as ConfigurableSources,
        userChose: true,
      })
    ).toBe("private");
  });

  it("moves off auto sync when the account's auth method cannot sync", () => {
    expect(
      resolveAccessType("sync", {
        ...context,
        connector: ValidSources.Sharepoint as ConfigurableSources,
        credential: {
          credential_json: { authentication_method: "client_secret" },
        },
      })
    ).toBe("public");
  });

  it("defaults to auto sync while no account is chosen", () => {
    expect(
      resolveAccessType("public", {
        ...context,
        connector: ValidSources.Sharepoint as ConfigurableSources,
      })
    ).toBe("sync");
  });

  it("keeps public below Business", () => {
    expect(
      resolveAccessType("public", {
        ...context,
        connector: ValidSources.GoogleDrive as ConfigurableSources,
        businessTier: false,
      })
    ).toBe("public");
  });
});
