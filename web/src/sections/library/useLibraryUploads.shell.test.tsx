import { render, screen } from "@tests/setup/test-utils";
import AppShell from "@/layouts/chromes/AppShell";
import { useLibraryUploads } from "@/sections/library/useLibraryUploads";

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  useRoutePathname: () => "/app/library/my-files",
}));
jest.mock("@/sections/sidebar/AppSidebar", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/lib/projects/providers", () => ({
  ProjectsProvider: ({ children }: { children: React.ReactNode }) => children,
}));
jest.mock("@/sections/integrations/RequiredIntegrationGate", () => ({
  __esModule: true,
  default: ({ children }: { children: React.ReactNode }) => children,
}));

function UploadButton() {
  const uploads = useLibraryUploads();
  return <button type="button">{typeof uploads.upload}</button>;
}

test("a page in the app shell can start Library uploads", () => {
  render(
    <AppShell>
      <UploadButton />
    </AppShell>
  );
  expect(screen.getByRole("button")).toHaveTextContent("function");
});
