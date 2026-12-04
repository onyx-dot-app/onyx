import { render, screen, setupUser } from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import type { PluginUploadResult } from "@/lib/skills/api";
import { SvgUploadCloud } from "@opal/icons";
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
    name_in_use: {
      name: "uploads:review-kit:review",
      used_by_plugin: "review-kit",
      used_by_source: "My uploads",
    },
  }),
  enabled: true,
  unchanged: false,
};

// Saves the upload from one button.
jest.mock("@/sections/plugins/UploadPluginForm", () => ({
  __esModule: true,
  UploadPluginForm: ({
    onSaved,
  }: {
    onSaved: (result: PluginUploadResult, needsAttention: boolean) => void;
  }) => (
    <button type="button" onClick={() => onSaved(saved, false)}>
      Save
    </button>
  ),
}));

afterEach(() => jest.restoreAllMocks());

test("a saved plugin with a skill that does not load says why", async () => {
  const warning = jest.spyOn(toast, "warning");
  const success = jest.spyOn(toast, "success");
  render(
    <UploadPluginFlow
      onClose={jest.fn()}
      page={{ trail: [], icon: SvgUploadCloud }}
    />
  );

  await setupUser().click(screen.getByRole("button", { name: "Save" }));

  expect(warning).toHaveBeenCalledWith(
    "Not loaded: uploads:review-kit:review is already used by review-kit (My uploads)"
  );
  expect(success).not.toHaveBeenCalled();
});

test("a save replaces the upload page, so Back does not reopen it", async () => {
  window.history.replaceState(null, "", "/app/customize/plugins/upload");
  const entries = window.history.length;
  const onClose = jest.fn();
  render(
    <UploadPluginFlow
      onClose={onClose}
      page={{ trail: [], icon: SvgUploadCloud }}
    />
  );

  await setupUser().click(screen.getByRole("button", { name: "Save" }));

  expect(window.location.pathname).toBe("/app/customize/plugins/kit");
  expect(window.history.length).toBe(entries);
  expect(onClose).not.toHaveBeenCalled();
});
