import { render, screen, setupUser } from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import type { PluginUploadResult } from "@/lib/skills/api";
import UploadPluginFlow from "@/sections/plugins/UploadPluginFlow";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => window.location.pathname,
  useSearchParams: () => new URLSearchParams(window.location.search),
}));

const saved: PluginUploadResult = {
  target: {
    kind: "new_plugin",
    plugin_id: null,
    plugin_name: "review-kit",
    version_number: 1,
    name_taken: false,
  },
  plugin: customFixture({
    id: "kit",
    name: "review-kit",
    kind: "plugin",
  }),
  enabled: true,
  unchanged: false,
};

let mockResult: PluginUploadResult = saved;
jest.mock("@/sections/plugins/ComposePluginForm", () => ({
  __esModule: true,
  default: ({ editing }: { editing?: { versionId: string } }) => (
    <p>File editor on {editing?.versionId ?? "starter files"}</p>
  ),
}));
jest.mock("@/sections/plugins/UploadPluginForm", () => ({
  __esModule: true,
  UploadPluginForm: ({
    onSaved,
  }: {
    onSaved: (result: PluginUploadResult, needsAttention: boolean) => void;
  }) => (
    <button type="button" onClick={() => onSaved(mockResult, false)}>
      Save
    </button>
  ),
}));

afterEach(() => {
  mockResult = saved;
  jest.restoreAllMocks();
});

test("a new version of a published plugin says that the organization still runs the published one", async () => {
  mockResult = {
    ...saved,
    target: {
      kind: "new_version",
      plugin_id: "kit",
      plugin_name: "review-kit",
      version_number: 3,
      name_taken: false,
    },
    plugin: customFixture({
      id: "kit",
      name: "review-kit",
      kind: "plugin",
      current_version_number: 3,
      published_version_number: 2,
    }),
  };
  const info = jest.spyOn(toast, "info");
  const success = jest.spyOn(toast, "success");
  render(
    <UploadPluginFlow pluginId="kit" onClose={jest.fn()} page={{ trail: [] }} />
  );

  await setupUser().click(screen.getByRole("button", { name: "Save" }));

  expect(info).toHaveBeenCalledWith(
    "Saved review-kit as Onyx version 3. The organization still runs version 2. To publish the update, use the Versions tab."
  );
  expect(success).not.toHaveBeenCalled();
});

test("the editor opens on the starter files, or on the files of a version", () => {
  const { unmount } = render(
    <UploadPluginFlow
      editor={{ kind: "create" }}
      onClose={jest.fn()}
      page={{ trail: [] }}
    />
  );
  expect(screen.getByText("File editor on starter files")).toBeVisible();
  unmount();

  render(
    <UploadPluginFlow
      pluginId="kit"
      editor={{ kind: "edit", versionId: "version-2" }}
      onClose={jest.fn()}
      page={{ trail: [] }}
    />
  );
  expect(screen.getByText("File editor on version-2")).toBeVisible();
});

test("a saved plugin says that Onyx added it", async () => {
  const warning = jest.spyOn(toast, "warning");
  const success = jest.spyOn(toast, "success");
  render(<UploadPluginFlow onClose={jest.fn()} page={{ trail: [] }} />);

  await setupUser().click(screen.getByRole("button", { name: "Save" }));

  expect(success).toHaveBeenCalledTimes(1);
  expect(warning).not.toHaveBeenCalled();
});

test("a save replaces the upload page, so Back does not reopen it", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins/upload");
  const entries = window.history.length;
  const onClose = jest.fn();
  render(<UploadPluginFlow onClose={onClose} page={{ trail: [] }} />);

  await setupUser().click(screen.getByRole("button", { name: "Save" }));

  expect(window.location.pathname).toBe("/app/customize/plugins/kit");
  expect(window.history.length).toBe(entries);
  expect(onClose).not.toHaveBeenCalled();
});
