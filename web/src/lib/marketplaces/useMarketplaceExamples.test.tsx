import { SWR_KEYS } from "@/lib/swr-keys";
import { fixtureResponse } from "@/lib/dev/fixtureRoutes";
import { act, renderHook } from "@tests/setup/test-utils";
import { SeedContext } from "@/lib/dev/hooks";
import { usePluginDetail } from "@/lib/plugins/hooks";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { useMarketplaceExamples } from "@/lib/marketplaces/useMarketplaceExamples";
import { skills } from "@/lib/dev/catalogExamples";
const now = Date.now();
it("keeps demo previews, sync, default access, login and removal private to the current session", () => {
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
  expect(
    result.current.marketplaces.find(
      (row) => row.repository === "demo-author/experiments"
    )?.syncing
  ).toBe(true);
  expect(demo().preview(source).added_company).toBe(true);
  expect(() => demo().create(request)).toThrow("already been added");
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
  expect(workshop()).toMatchObject({ syncing: false, login_user: login });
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
});

it("matches normalized source fields and never overwrites a different ref", () => {
  const { result } = renderHook(() =>
    useMarketplaceExamples(skills, now, true, true, "admin")
  );
  const demo = () => result.current.marketplaceDemo!;
  const source = {
    repository: "https://github.com/DEMO-STUDIO/field-guides.git",
    folder: "/",
    ref: "main",
  };
  expect(demo().preview(source).added_company).toBe(true);
  expect(demo().preview({ ...source, folder: "other" }).added_company).toBe(
    false
  );
  const branch = { ...source, ref: "a".repeat(40) };
  expect(demo().preview(branch).added_company).toBe(false);
  act(() => {
    demo().create({
      ...branch,
      name: "Field guides",
      scope: "company",
      default_installation_policy: "AVAILABLE",
    });
  });
  expect(demo().preview(branch)).toMatchObject({
    added_company: true,
    revision: branch.ref,
  });
  expect(
    result.current.marketplaces.find((row) => row.ref === branch.ref)
      ?.last_synced_revision
  ).toBe(branch.ref);
  expect(demo().preview(source).added_company).toBe(true);
  expect(
    result.current.marketplaces.filter(
      (row) => row.repository === "demo-studio/field-guides"
    )
  ).toHaveLength(2);
});

it("preserves personal and company plugin links across removal, repair and reset", async () => {
  const { result } = renderHook(() =>
    useMarketplaceExamples(skills, now, true, true, "admin")
  );
  const demo = () => result.current.marketplaceDemo!;
  const source = {
    repository: "demo-author/notebook",
    ref: "workshop",
    folder: " /collections/personal/ ",
  };
  const personal = result.current.marketplaces.find(
    (row) => row.repository === source.repository
  )!;
  const request = {
    ...source,
    name: "Field guides",
    scope: "company",
    default_installation_policy: "AVAILABLE",
  } as const;
  expect(() => demo().create({ ...request, scope: "personal" })).toThrow(
    "already been added"
  );
  act(() => {
    demo().create(request);
  });
  const company = result.current.marketplaces.find(
    (row) => row.repository === source.repository && row.scope === "company"
  )!;
  expect(company.id).not.toBe(personal.id);
  expect(demo().preview(source)).toMatchObject({
    added_personal: true,
    added_company: true,
  });
  expect(company.plugins[0]!.id).not.toBe(personal.plugins[0]!.id);
  for (const row of [company, personal]) {
    const id = row.plugins[0]!.id;
    expect(row.entries[0]?.plugin_id).toBe(id);
    const plugin = result.current.plugins.find((item) => item.id === id)!;
    expect(plugin.marketplace?.id).toBe(row.id);
    const detail = await fixtureResponse(SWR_KEYS.userSkill(id), "GET").json();
    expect(detail).toMatchObject({
      id,
      marketplace: { id: row.id },
      enabled: plugin.enabled,
      required_for_user: plugin.required_for_user,
      default_installation_policy: plugin.default_installation_policy,
    });
  }
  act(() => {
    demo().remove(personal.id);
    demo().access(company.id, "REQUIRED");
  });
  const id = company.plugins[0]!.id;
  const key = SWR_KEYS.userSkill(id);
  const fetch = mockFetch({ [key]: () => fixtureResponse(key, "GET") });
  try {
    const detail = renderHook(() => usePluginDetail(id), {
      wrapper: ({ children }) => (
        <SeedContext.Provider value={{ plugins: result.current.plugins }}>
          {children}
        </SeedContext.Provider>
      ),
    });
    await act(async () => {
      await detail.result.current.refresh();
    });
    expect(detail.result.current.data).toMatchObject({
      default_installation_policy: "REQUIRED",
      required_for_user: true,
    });
  } finally {
    fetch.mockRestore();
  }
  expect(demo().preview(source)).toMatchObject({
    added_personal: false,
    added_company: true,
  });
  act(() => {
    expect(demo().reseed(false)).toEqual(new Set());
  });
  expect(demo().preview(source)).toMatchObject({
    added_personal: true,
    added_company: true,
  });
  expect(
    result.current.marketplaces.find((row) => row.id === company.id)
      ?.default_installation_policy
  ).toBe("REQUIRED");
  act(() => {
    expect(demo().reseed(true)).toEqual(
      new Set([company.id, ...company.plugins.map((p) => p.id)])
    );
  });
  expect(demo().preview(source)).toMatchObject({
    added_personal: true,
    added_company: false,
  });
});
