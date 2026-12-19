import { render, screen } from "@tests/setup/test-utils";
import AutomationsPage from "@/views/admin/AutomationsPage";

const LONG_EMAIL =
  "alexandra.montgomery-richardson.customer-success-lead@northwind-enterprise-holdings.example.com";

jest.mock("swr", () => ({
  __esModule: true,
  ...jest.requireActual("swr"),
  default: () => ({
    data: {
      items: [
        {
          id: "task",
          name: "Customer health summary",
          status: "ACTIVE",
          owner_id: "owner",
          owner_email: LONG_EMAIL,
          owner_is_active: true,
          last_run: null,
        },
      ],
    },
    isLoading: false,
    error: undefined,
    mutate: jest.fn(),
  }),
}));

it("cuts a long owner email instead of widening its column", async () => {
  render(<AutomationsPage />);

  const email = await screen.findByText(LONG_EMAIL);
  // A truncating cell gets a zero width with a full-width minimum, so its
  // content cannot push the Status and Last Run columns out of the table.
  const cell = email.closest(".tbl-cell-inner");
  expect(cell).toHaveClass("w-0", "min-w-full");
  expect(email).toHaveClass("truncate");
});
