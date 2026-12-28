import {
  marketplaceSyncState,
  MARKETPLACE_DEFAULT_POLICIES,
} from "@/lib/marketplaces/utils";
import { SWR_KEYS } from "@/lib/swr-keys";
import { skills } from "./catalogExamples";
import { isFixtureId } from "./fixtureIds";
import { fixtureResponse } from "./fixtureRoutes";
import { marketplaceExamples } from "./marketplaceExamples";

const now = Date.now();
const rows = marketplaceExamples(skills, now, false);

it("covers sync, visibility, access, pagination and entry states", () => {
  expect(new Set(rows.map(marketplaceSyncState))).toEqual(
    new Set(["syncing", "not_synced", "synced", "failed"])
  );
  expect(new Set(rows.map((row) => row.default_installation_policy))).toEqual(
    new Set([null, ...MARKETPLACE_DEFAULT_POLICIES])
  );
  expect(rows.some((row) => row.last_error && row.plugins.length)).toBe(true);
  expect(rows.some((row) => row.last_synced_at && !row.entries.length)).toBe(
    true
  );
  expect(rows.some((row) => row.plugins.length > 10)).toBe(true);
  expect(rows.some((row) => row.plugin_count === 1)).toBe(true);
  const entries = rows.flatMap((row) => row.entries);
  expect(new Set(entries.map((entry) => entry.status))).toEqual(
    new Set(["ok", "blocked", "not_supported"])
  );
  expect(
    entries.some((entry) => entry.plugin_id && entry.unused_parts.length)
  ).toBe(true);
  for (const row of rows) expect(row.can_manage).toBe(row.scope === "personal");
  expect(
    marketplaceExamples(skills, now, true).every((row) => row.can_manage)
  ).toBe(true);
});

it("links each successful entry to one plugin and confines writes to the fixture routes", async () => {
  const linked = skills.filter((skill) => skill.marketplace);
  const ids = rows.flatMap((row) => row.plugins.map((plugin) => plugin.id));
  expect(new Set(ids).size).toBe(ids.length);
  expect(new Set(ids)).toEqual(new Set(linked.map((skill) => skill.id)));
  for (const row of rows) {
    expect(isFixtureId(row.id)).toBe(true);
    expect(fixtureResponse(SWR_KEYS.marketplace(row.id), "DELETE").status).toBe(
      409
    );
    expect(row.plugin_count).toBe(row.plugins.length);
    expect(
      row.entries
        .filter((entry) => entry.status === "ok")
        .map((entry) => entry.plugin_id)
    ).toEqual(row.plugins.map((plugin) => plugin.id));
    for (const plugin of row.plugins) {
      expect(
        row.entries.find((entry) => entry.plugin_id === plugin.id)?.key
      ).toBe(plugin.name);
      const detail = await fixtureResponse(
        SWR_KEYS.userSkill(plugin.id),
        "GET"
      ).json();
      expect(detail).toMatchObject({
        ...plugin,
        marketplace: {
          id: row.id,
          name: row.name,
          repository: row.repository,
          personal: row.scope === "personal",
        },
      });
    }
  }
});
