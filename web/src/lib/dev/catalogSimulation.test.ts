import { marketplacePluginCopy } from "./marketplaceExamples";
import type { WorkspaceSeedState } from "@onyx-ai/shared/api";
import { SWR_KEYS } from "@/lib/swr-keys";
import { fixtureResponse } from "./fixtureRoutes";
import { skillInstallState } from "@/lib/customize/skills";
import { panelShowsSkill } from "@/lib/plugins/directory";
import { integrations, skills } from "./catalogExamples";
import { recordedCatalog, catalogHistory } from "./catalogSimulation";

const catalog = {
  plugins: skills.filter((s) => s.kind === "plugin"),
  skills: skills.filter((s) => s.kind === "skill"),
  integrations,
};
function workspace(
  plugin: string,
  review: string,
  connection: string
): WorkspaceSeedState {
  const record = { category: "", detail: "", title: "" };
  return {
    profiles: {},
    ids: {},
    runs: [],
    revision: null,
    run_chats: {},
    mock_chats: [],
    gallery: { ids: [], total: 0, kept: 0 },
    records: [
      { ...record, id: "plugin", scope: "plugins", state: plugin },
      { ...record, id: "review", scope: "skills", state: review },
      { ...record, id: "connection", scope: "integrations", state: connection },
    ],
  };
}
it.each([
  ["Installed", "installed"],
  ["Available", "install"],
  ["Restricted", "unavailable"],
])("keeps the plugin listed once while %s", (state, install) => {
  const { plugins } = recordedCatalog(
    catalog,
    workspace(state, "Draft", "Connected")
  );
  expect(plugins.map((s) => s.id)).toEqual(catalog.plugins.map((s) => s.id));
  const plugin = plugins.find((s) => s.name === "incident-review")!;
  expect(panelShowsSkill(plugin, "customize")).toBe(true);
  expect(skillInstallState(plugin)).toBe(install);

  const without = {
    ...catalog,
    plugins: catalog.plugins.filter((s) => s.id !== plugin.id),
  };
  expect(
    recordedCatalog(without, workspace(state, "Draft", "Connected")).plugins
  ).toEqual(without.plugins);
});

it.each(["Installed", "Available", "Restricted", "Updated"])(
  "keeps the %s plugin history consistent with its files",
  async (state) => {
    const { plugins } = recordedCatalog(
      catalog,
      workspace(state, "Draft", "Connected")
    );
    const plugin = plugins.find((s) => s.name === "incident-review")!;
    for (const version of catalogHistory(plugin).versions) {
      const { text } = await fixtureResponse(
        SWR_KEYS.pluginVersionFile(
          plugin.id,
          version.id,
          ".claude-plugin/plugin.json"
        ),
        "GET"
      ).json();
      expect(JSON.parse(text).version).toBe(version.manifest_version);
      if (version.is_current) {
        expect(version.manifest_version).toBe(plugin.plugin?.manifest?.version);
      }
    }
  }
);

it.each([
  ["Pending review", "pending", "review_requested"],
  ["Published", "published", "approved"],
  ["Changes requested", "denied", "denied"],
  ["Draft", "draft", "version_saved"],
])(
  "shows the %s review in the detail, history and activity",
  (state, status, event) => {
    const result = recordedCatalog(
      catalog,
      workspace("Installed", state, "Connected")
    );
    const skill = result.skills.find((s) => s.name === "release-notes")!;
    expect(skill.published_version_number).toBe(
      state === "Published" ? 2 : null
    );
    expect(skill.pending_version_number).toBe(
      state === "Pending review" ? 2 : null
    );
    expect(!!skill.denied_review).toBe(state === "Changes requested");
    expect(catalogHistory(skill).versions[0]?.review_status).toBe(status);
    expect(catalogHistory(skill).events[0]?.kind).toBe(event);
  }
);

it.each([
  ["Expired", "not_connected", "sign_in_expired"],
  ["Connected", "connected", null],
  ["Restricted", "not_available", "no_access"],
])(
  "projects %s access onto both plugins that use Field notes",
  (state, access, reason) => {
    const result = recordedCatalog(
      catalog,
      workspace("Installed", "Draft", state!)
    );
    const field = result.integrations.find((i) => i.name === "Field notes")!;
    expect(field.access).toMatchObject({ state: access, reason });
    const linked = result.plugins.filter((s) =>
      s.integration_ids.includes(field.id)
    );
    expect(linked.map((s) => s.name)).toEqual(field.used_by_plugins);
    for (const plugin of linked) {
      const needs = plugin.plugin!.needs;
      expect(
        needs.find((need) => need.integration_id === field.id)
      ).toMatchObject({ state: access, reason });
      expect(plugin.available_count).toBe(
        needs.filter((n) => n.state === "connected").length
      );
    }
    expect(
      catalog.integrations.find((i) => i.id === field.id)?.access.state
    ).toBe("connected");
  }
);

it("keeps the installed state of a second ref independent of the demo command", () => {
  const plugin = catalog.plugins.find((row) => row.name === "incident-review")!;
  const copy = marketplacePluginCopy(
    catalog.plugins,
    plugin.id.slice(0, -3) + "2" + plugin.id.slice(-2)
  )!;
  const { plugins } = recordedCatalog(
    { ...catalog, plugins: [copy, plugin] },
    workspace("Available", "Draft", "Connected")
  );
  expect(plugins[0]).toEqual(copy);
  expect(plugins[1]).toMatchObject({ enabled: false, can_toggle: true });
});
