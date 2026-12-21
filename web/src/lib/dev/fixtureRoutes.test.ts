import { SWR_KEYS } from "@/lib/swr-keys";
import { integrations, skills } from "./catalogExamples";
import { fixtureResponse } from "./fixtureRoutes";

it("serves the version, files, review activity and sharing tabs for editable examples", async () => {
  const editable = skills.filter((skill) => skill.user_permission !== "VIEWER");
  expect(editable.map((skill) => skill.name)).toEqual(
    expect.arrayContaining(["Research desk", "Travel planner"])
  );
  for (const skill of editable) {
    const { id, current_version_id: version } = skill;
    if (!version) throw new Error("Missing current version");
    const versions = await fixtureResponse(
      SWR_KEYS.pluginVersions(id),
      "GET"
    ).json();
    expect(versions).toContainEqual(
      expect.objectContaining({
        id: version,
        is_current: true,
        review_status: skill.denied_review ? "denied" : "pending",
      })
    );
    const preview = await fixtureResponse(
      SWR_KEYS.pluginVersion(id, version),
      "GET"
    ).json();
    expect(preview.instructions_markdown).toBe(skill.instructions_markdown);
    const paths = skill.plugin
      ? [
          "README.md",
          ".claude-plugin/plugin.json",
          ...skill.plugin.skills.map((child) => child.path + "/SKILL.md"),
        ]
      : ["SKILL.md"];
    for (const path of paths) {
      if (skill.plugin)
        expect(preview.files).toContainEqual(expect.objectContaining({ path }));
      const file = await fixtureResponse(
        SWR_KEYS.pluginVersionFile(id, version, path),
        "GET"
      ).json();
      expect(file.text).toBeTruthy();
      expect(
        await fixtureResponse(SWR_KEYS.userSkillFile(id, path), "GET").json()
      ).toEqual({ text: file.text });
    }
    expect(
      fixtureResponse(
        SWR_KEYS.pluginVersionFile(id, version, "../missing"),
        "GET"
      ).status
    ).toBe(404);
    expect(
      await fixtureResponse(
        SWR_KEYS.pluginVersionChanges(id, version),
        "GET"
      ).json()
    ).toContainEqual(
      expect.objectContaining({ path: paths[0], status: "added" })
    );
    const activity = await fixtureResponse(
      SWR_KEYS.pluginActivity(id),
      "GET"
    ).json();
    expect(activity[0]).toMatchObject({
      kind: skill.denied_review ? "denied" : "review_requested",
      version_number: skill.current_version_number,
    });
    expect(
      await fixtureResponse(SWR_KEYS.pluginSharing(id), "GET").json()
    ).toEqual(skill);
    expect(fixtureResponse(SWR_KEYS.pluginSharing(id), "PATCH").status).toBe(
      409
    );
  }
});

it("loads Configuration for the member's private MCP server without accepting writes", async () => {
  const item = integrations.find((integration) => integration.private_to_you)!;
  const url = SWR_KEYS.integrationConfiguration(item.id);
  expect(await fixtureResponse(url, "GET").json()).toMatchObject({
    id: item.id,
    auth_method: item.auth_method,
    config: {
      shape: "mcp_server",
      server_url: item.server_url,
      transport: "STREAMABLE_HTTP",
      products: [],
    },
    group_settings: [],
    user_grants: [],
  });
  expect(fixtureResponse(url, "PUT").status).toBe(409);
});

it.each(skills.filter((item) => item.plugin))(
  "downloads a valid manifest and the listed files for $name",
  async (plugin) => {
    const { ZipReader, Uint8ArrayReader, TextWriter } =
      await import("@zip.js/zip.js");
    const url = SWR_KEYS.pluginVersion(plugin.id, plugin.current_version_id!);
    const { files } = await fixtureResponse(url, "GET").json();
    const response = fixtureResponse(url + "/bundle", "GET");
    expect(response.headers.get("Content-Type")).toBe("application/zip");
    const archive = new ZipReader(
      new Uint8ArrayReader(new Uint8Array(await response.arrayBuffer()))
    );
    const entries = await archive.getEntries();
    expect(
      entries.map((entry) => ({
        path: entry.filename,
        size: entry.uncompressedSize,
      }))
    ).toEqual(files);
    for (const child of plugin.plugin?.skills ?? []) {
      expect(entries.map((entry) => entry.filename)).toContain(
        `skills/${child.name}/SKILL.md`
      );
    }
    const manifest = entries.find(
      (entry) => entry.filename === ".claude-plugin/plugin.json"
    );
    if (!manifest || manifest.directory) throw new Error("Missing manifest");
    const text = await manifest.getData(new TextWriter());
    await archive.close();
    const { name, version, mcpServers } = JSON.parse(text);
    for (const need of plugin.plugin?.needs ?? []) {
      expect(mcpServers[need.name]).toEqual({
        type: need.transport === "streamable_http" ? "http" : need.transport,
        url: need.url ?? undefined,
      });
    }
    expect(version).toBe(plugin.plugin?.manifest?.version);
    expect(name).toMatch(/^[a-z0-9]+(?:-[a-z0-9]+)*$/);
    expect(name).toBe(plugin.name.toLowerCase().replaceAll(" ", "-"));
  }
);

it("omits comparison text when the requested version is already published", async () => {
  const plugin = skills.find((item) => item.name === "Engineering toolkit")!;
  const version = plugin.current_version_id!;
  expect(plugin.published_version_number).toBe(plugin.current_version_number);
  const file = await fixtureResponse(
    SWR_KEYS.pluginVersionFile(plugin.id, version, "README.md"),
    "GET"
  ).json();
  expect(file.text).toContain(plugin.name);
  expect(file.published_text).toBeNull();
  expect(
    await fixtureResponse(
      SWR_KEYS.pluginVersionChanges(plugin.id, version),
      "GET"
    ).json()
  ).toEqual([]);
});

it.each(["Engineering toolkit", "release-notes", "customer-briefing"])(
  "compares current and previous files for %s",
  async (name) => {
    const { id } = skills.find((skill) => skill.name === name)!;
    const [current, previous] = await fixtureResponse(
      SWR_KEYS.pluginVersions(id),
      "GET"
    ).json();
    expect(current.id).not.toEqual(previous.id);
    expect(current.user_runs).toBe(true);
    expect(previous.user_runs).toBe(false);
    const diff = async (version: string, base: string) =>
      fixtureResponse(
        SWR_KEYS.pluginVersionChanges(id, version, base),
        "GET"
      ).json();
    const changes = await diff(current.id, previous.id);
    expect(changes).toContainEqual(
      expect.objectContaining({ status: "modified" })
    );
    expect(
      fixtureResponse(
        SWR_KEYS.pluginVersionChanges(id, current.id, "missing"),
        "GET"
      ).status
    ).toBe(404);
    if (name === "Engineering toolkit") {
      expect(changes).toContainEqual(
        expect.objectContaining({ status: "added", path: "hooks/hooks.json" })
      );
      expect(await diff(previous.id, current.id)).toContainEqual(
        expect.objectContaining({ status: "removed", path: "hooks/hooks.json" })
      );
    }
  }
);

it("shows connected actions with effective policies and reverse plugin usage", async () => {
  const item = integrations.find(
    (integration) => integration.name === "Field notes"
  )!;
  expect(item.used_by_plugins).toEqual(
    expect.arrayContaining(["Engineering toolkit", "Research desk"])
  );
  const { actions } = await fixtureResponse(
    SWR_KEYS.integration(item.id),
    "GET"
  ).json();
  expect(actions).toEqual(
    ["auto", "ask", "blocked"].map((effective_admin_policy) =>
      expect.objectContaining({ effective_admin_policy })
    )
  );
  expect(
    (
      await fixtureResponse(
        SWR_KEYS.integrationActionPolicies(item.id),
        "GET"
      ).json()
    ).actions
  ).toEqual(actions);
});

it("exports plugin hooks in the bundle importer format", async () => {
  const plugin = skills.find(({ name }) => name === "Engineering toolkit")!;
  const { text } = await fixtureResponse(
    SWR_KEYS.pluginVersionFile(
      plugin.id,
      plugin.current_version_id!,
      "hooks/hooks.json"
    ),
    "GET"
  ).json();
  expect(JSON.parse(text)).toEqual({
    hooks: {
      PreToolUse: [
        {
          matcher: "Bash",
          hooks: [
            {
              type: "command",
              command: "printf 'Checking build inputs'",
              timeout: 5,
              onFailure: "block",
            },
          ],
        },
      ],
      Notification: [{ hooks: [{ type: "prompt" }] }],
    },
  });
});

it.each(skills.filter((skill) => skill.plugin))(
  "keeps the manifest in every $name version consistent with its files",
  async (plugin) => {
    const versions = await fixtureResponse(
      SWR_KEYS.pluginVersions(plugin.id),
      "GET"
    ).json();
    expect(versions).toHaveLength(2);
    for (const version of versions) {
      const { text } = await fixtureResponse(
        SWR_KEYS.pluginVersionFile(
          plugin.id,
          version.id,
          ".claude-plugin/plugin.json"
        ),
        "GET"
      ).json();
      expect(JSON.parse(text).version).toBe(version.manifest_version);
      if (version.is_current)
        expect(version.manifest_version).toBe(plugin.plugin?.manifest?.version);
    }
  }
);

it("leaves installation to persisted plugins", () => {
  for (const skill of skills) {
    expect(skill.can_toggle).toBe(false);
    expect(
      fixtureResponse(SWR_KEYS.userSkill(skill.id) + "/enabled", "PUT").status
    ).toBe(409);
  }
});
