import type { WorkspaceSeedState } from "@onyx-ai/shared/api";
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
  const record = { category: "", detail: "", title: "", actions: [] };
  return {
    profiles: {},
    ids: {},
    history: [],
    run_chats: [],
    gallery: { ids: [], total: 0, kept: 0 },
    records: [
      { ...record, id: "plugin", scope: "plugins", state: plugin },
      { ...record, id: "review", scope: "skills", state: review },
      { ...record, id: "connection", scope: "integrations", state: connection },
    ],
  };
}
it.each([
  ["Installed", "installed", "1.2.0"],
  ["Updated", "installed", "1.3.0"],
  ["Removed", "unavailable", "1.2.0"],
  ["Available", "install", "1.2.0"],
  ["Restricted", "unavailable", "1.2.0"],
])("keeps the plugin listed once while %s", (state, install, version) => {
  const { plugins } = recordedCatalog(
    catalog,
    workspace(state, "Draft", "Connected")
  );
  expect(plugins.map((s) => s.id)).toEqual(catalog.plugins.map((s) => s.id));
  const plugin = plugins.find((s) => s.name === "incident-review")!;
  expect(panelShowsSkill(plugin, "customize")).toBe(true);
  expect(skillInstallState(plugin)).toBe(install);
  expect(plugin.plugin?.manifest?.version).toBe(version);
  expect(catalogHistory(plugin).versions[0]?.manifest_version).toBe(version);
  const without = {
    ...catalog,
    plugins: catalog.plugins.filter((s) => s.id !== plugin.id),
  };
  expect(
    recordedCatalog(without, workspace(state, "Draft", "Connected")).plugins
  ).toEqual(without.plugins);
});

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
