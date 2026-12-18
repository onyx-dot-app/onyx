import { act, renderHook } from "@testing-library/react";
import { useMarketplaceExamples } from "@/lib/marketplaces/useMarketplaceExamples";
import { skills } from "@/lib/dev/catalogExamples";
const now = Date.now();
it("keeps demo previews, sync, default access, login and removal private to the current session", () => {
  jest.useFakeTimers();
  try {
    const source = {
      repository: "https://github.com/demo-studio/workshop.git",
      folder: null,
      ref: null,
    };
    const request = {
      ...source,
      scope: "company",
      name: "Workshop",
      default_installation_policy: "AVAILABLE",
    } as const;
    const { result, rerender } = renderHook(
      (id: string) => useMarketplaceExamples(skills, now, true, true, id),
      { initialProps: "first" }
    );
    const demo = () => result.current.marketplaceDemo!;
    const workshop = () =>
      result.current.marketplaces.find((row) => row.name === "Workshop");
    expect(workshop()).toBeUndefined();
    const preview = demo().preview(source);
    expect(preview.entries.map((entry) => entry.status)).toEqual([
      "ok",
      "checked_during_sync",
      "blocked",
      "not_supported",
    ]);
    expect(preview.entries[1]?.source).toBe("demo-studio/sprint-recap");
    expect(demo().preview({ ...source, ref: "missing" }).status).toBe("failed");
    expect(() => demo().preview({ ...source, ref: "rate-limited" })).toThrow(
      expect.objectContaining({ status: 429 })
    );
    act(() => {
      demo().create(request);
    });
    const id = workshop()!.id;
    expect(workshop()!.syncing).toBe(true);
    expect(demo().preview(source).added_company).toBe(true);
    expect(() => demo().create(request)).toThrow("already been added");
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    expect(workshop()).toMatchObject({
      syncing: false,
      last_synced_at: expect.any(String),
    });
    act(() => {
      demo().access(id, "REQUIRED");
    });
    const linked = () =>
      result.current.plugins.filter((plugin) => plugin.marketplace?.id === id);
    expect(linked()).toHaveLength(2);
    expect(linked().every((plugin) => plugin.required_for_user)).toBe(true);
    const login = { id: "demo-user", email: "basic@onyx.app" };
    act(() => {
      demo().sync(id, login);
    });
    expect(workshop()).toMatchObject({ syncing: true, login_user: login });
    act(() => {
      demo().remove(id);
    });
    expect(workshop()).toBeUndefined();
    expect(linked()).toHaveLength(0);
    act(() => {
      demo().create(request);
    });
    rerender("second");
    expect(workshop()).toBeUndefined();
  } finally {
    jest.useRealTimers();
  }
});
