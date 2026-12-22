/**
 * @jest-environment jsdom
 */
import { ToastProvider } from "@opal/layouts";
import AdminLayout from "@/app/ee/layout";
import { fetchStandardSettingsSS } from "@/lib/settings/svcSS";
import type { Settings } from "@/lib/settings/types";
import { render, screen } from "@tests/setup/test-utils";

const mockGo = jest.fn();

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({ go: mockGo }),
}));
jest.mock("@/lib/settings/svcSS", () => ({
  fetchStandardSettingsSS: jest.fn(),
}));

async function renderLayout(settings: Partial<Settings>) {
  jest.mocked(fetchStandardSettingsSS).mockResolvedValue(settings as Settings);
  const layout = await AdminLayout({ children: <p>Licensed page</p> });
  render(<ToastProvider>{layout}</ToastProvider>);
}

beforeEach(() => mockGo.mockClear());

test("an unlicensed deployment redirects to the app and explains why", async () => {
  await renderLayout({ ee_features_enabled: false });

  expect(await screen.findByText(/requires a license/i)).toBeVisible();
  expect(mockGo).toHaveBeenCalledWith("/app", { replace: true });
  expect(screen.queryByText("Licensed page")).not.toBeInTheDocument();
});

test("a licensed deployment shows the page", async () => {
  await renderLayout({ ee_features_enabled: true });

  expect(screen.getByText("Licensed page")).toBeVisible();
  expect(mockGo).not.toHaveBeenCalled();
});
