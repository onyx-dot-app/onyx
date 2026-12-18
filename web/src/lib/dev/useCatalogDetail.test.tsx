import type { ReactNode } from "react";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { renderHook, act } from "@tests/setup/test-utils";
import { usePluginDetail } from "@/lib/plugins/hooks";
import { usePluginEnablement } from "@/lib/skills/hooks";
import { skills } from "./catalogExamples";
import { SeedContext } from "./hooks";
import { useSkillVersions, usePluginActivity } from "./useCatalogDetail";

afterEach(() => {
  jest.restoreAllMocks();
});

it("keeps open details current and sends install/remove only to the demo command", async () => {
  const fetchMock = mockFetch({});
  const executeDemo = jest.fn().mockResolvedValue(undefined);
  const plugin = skills.find((row) => row.name === "incident-review")!;
  let row = { ...plugin, enabled: false, can_toggle: true };
  function Provider({ children }: { children: ReactNode }) {
    return (
      <SeedContext.Provider value={{ plugins: [row], executeDemo }}>
        {children}
      </SeedContext.Provider>
    );
  }
  const { result, rerender } = renderHook(
    () => ({
      detail: usePluginDetail(row.id),
      versions: useSkillVersions(row.id),
      events: usePluginActivity(row.id),
      toggle: usePluginEnablement(jest.fn()),
    }),
    { wrapper: Provider }
  );
  expect(result.current.detail.data?.enabled).toBe(false);
  await act(() => result.current.toggle.setEnabled(row, true));
  expect(executeDemo).toHaveBeenCalledWith({ id: "plugin", action: "install" });
  row = {
    ...row,
    enabled: true,
  };
  rerender();
  expect(result.current.detail.data?.enabled).toBe(true);
  expect(result.current.versions.data?.[0]?.version_number).toBe(
    plugin.current_version_number
  );
  expect(result.current.events.data?.[0]?.version_number).toBe(
    plugin.current_version_number
  );
  await act(() => result.current.toggle.setEnabled(row, false));
  expect(executeDemo).toHaveBeenCalledWith({ id: "plugin", action: "remove" });
  expect(fetchMock).not.toHaveBeenCalled();
});
