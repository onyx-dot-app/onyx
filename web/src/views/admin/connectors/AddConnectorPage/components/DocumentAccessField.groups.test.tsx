import { render, screen, waitFor } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { Formik } from "formik";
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
jest.mock("@/lib/tiers/hooks", () => ({
  ...jest.requireActual("@/lib/tiers/hooks"),
  useTierAtLeast: () => true,
}));
jest.mock("@/hooks/useShareableGroups", () => ({
  __esModule: true,
  default: jest.fn(),
}));
jest.mock("@/lib/hooks", () => ({
  useUserGroups: jest.fn(),
}));

const useShareableGroups = jest.requireMock(
  "@/hooks/useShareableGroups"
).default;
const { useUserGroups } = jest.requireMock("@/lib/hooks");

const groupPicker = () =>
  screen.getByPlaceholderText(
    "Add groups to restrict access to this connector"
  );

Element.prototype.scrollIntoView = jest.fn();

const GROUPS = [
  { id: 1, name: "Engineering", member_count: 2 },
  { id: 2, name: "Sales", member_count: 1 },
];

/** A private Web connector: no Auto Sync, so Specific Groups shows. */
function renderPrivate() {
  return render(
    <Formik
      initialValues={{
        access_type: "private",
        groups: [],
        data_access_group_ids: [],
      }}
      onSubmit={() => {}}
    >
      {({ values }) => (
        <>
          <DocumentAccessField
            connector={ValidSources.Web as ConfigurableSources}
          />
          <output data-testid="data-access">
            {JSON.stringify(values.data_access_group_ids)}
          </output>
          <output data-testid="groups">{JSON.stringify(values.groups)}</output>
        </>
      )}
    </Formik>
  );
}

describe("DocumentAccessField Specific Groups", () => {
  beforeEach(() => {
    useUserGroups.mockReturnValue({
      data: [],
      isLoading: false,
      error: "",
    });
    useShareableGroups.mockReturnValue({
      data: GROUPS,
      isLoading: false,
      error: undefined,
    });
  });

  it("starts with no reader groups and loads shareable groups", () => {
    renderPrivate();

    expect(useShareableGroups).toHaveBeenCalledWith(true, undefined, true);
    expect(useUserGroups).toHaveBeenCalledWith(false);
    expect(screen.getByTestId("data-access")).toHaveTextContent("[]");
  });

  it("puts a picked group in data_access_group_ids, not groups", async () => {
    const user = userEvent.setup({ delay: null });
    renderPrivate();

    await user.click(groupPicker());
    await user.click(await screen.findByRole("option", { name: /Sales/ }));

    await waitFor(() =>
      expect(screen.getByTestId("data-access")).toHaveTextContent("[2]")
    );
    expect(screen.getByTestId("groups")).toHaveTextContent("[]");
  });

  it("reports a failed group load and locks the picker", () => {
    useShareableGroups.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: "boom",
    });
    renderPrivate();

    expect(
      screen.getByText("Could not load groups. Reload the page to try again.")
    ).toBeInTheDocument();
    expect(groupPicker()).toBeDisabled();
  });
});
