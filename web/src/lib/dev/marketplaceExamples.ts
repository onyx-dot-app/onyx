import type {
  MarketplaceDetail,
  MarketplaceEntry,
  MarketplacePreview,
  MarketplaceSource,
  SkillMarketplace,
} from "@/lib/marketplaces/types";
import type { Skill, SkillInstallationPolicy } from "@/lib/skills/types";
import type { PluginUnusedPart } from "@/lib/plugins/types";

interface Catalog {
  name: string;
  repository: string;
  folder?: string;
  ref?: string;
  policy: SkillInstallationPolicy | null;
  syncedDaysAgo: number | null;
  syncing?: boolean;
  error?: string;
  plugins: [
    name: string,
    instructions: string,
    policy?: SkillInstallationPolicy,
    unused?: PluginUnusedPart[],
  ][];
  rejected?: MarketplaceEntry[];
}

export const workshopRepository = "demo-studio/workshop";

const rejected: MarketplaceEntry[] = [
  {
    key: "external-script",
    path: "plugins/external-script",
    status: "blocked",
    reason: "The plugin path points outside the repository.",
    reason_code: null,
    unused_parts: [],
    plugin_id: null,
  },
  {
    key: "terminal-themes",
    path: "plugins/terminal-themes",
    status: "not_supported",
    reason: null,
    reason_code: "skills_and_mcp_only",
    unused_parts: ["themes"],
    plugin_id: null,
  },
];

const catalogs: Catalog[] = [
  {
    name: "Field guides",
    repository: "demo-studio/field-guides",
    policy: "DEFAULT",
    syncedDaysAgo: 1,
    plugins: [
      [
        "Incident review",
        "Build an incident timeline and assign each follow-up to an owner.",
        "DEFAULT",
        ["agents", "commands"],
      ],
      [
        "Launch readiness",
        "Check the launch plan for dependencies, missing owners and rollback criteria.",
        "REQUIRED",
      ],
      [
        "Customer briefing",
        "Turn account notes into a briefing with open questions and recent decisions.",
        "AVAILABLE",
      ],
      [
        "Budget review",
        "Compare planned and actual spend and flag unexplained differences.",
        "NOT_AVAILABLE",
      ],
      [
        "Hiring rubric",
        "Map interview evidence to each requirement in the role description.",
      ],
      [
        "Support handoff",
        "Summarize the issue, reproduction steps and outstanding customer requests.",
      ],
      [
        "Experiment plan",
        "Define a hypothesis, a success metric and a stopping rule.",
      ],
      [
        "Migration planner",
        "Inventory dependencies and order the migration steps by risk.",
      ],
      [
        "Design critique",
        "Review a design for consistency, accessibility and missing states.",
      ],
      [
        "API changelog",
        "List breaking API changes with a migration example for each.",
      ],
      [
        "Capacity forecast",
        "Project capacity from weekly usage and flag likely bottlenecks.",
      ],
      [
        "Roadmap digest",
        "Group roadmap changes by audience and highlight revised dates.",
      ],
    ],
    rejected,
  },
  {
    name: "Field guides",
    repository: "demo-author/notebook",
    folder: "collections/personal",
    ref: "workshop",
    policy: null,
    syncedDaysAgo: 0,
    plugins: [
      [
        "Reading journal",
        "Compare the author's claims with the cited sources and list unanswered questions.",
      ],
    ],
  },
  {
    name: "Operations",
    repository: "demo-studio/operations",
    ref: "release/2026",
    policy: "REQUIRED",
    syncedDaysAgo: 42,
    error:
      "Repository access was revoked. The last successful sync is still available.",
    plugins: [
      [
        "Shift handoff",
        "List active incidents, pending alerts and the next person on call.",
      ],
    ],
  },
  {
    name: "Partner tools",
    repository: "demo-studio/partners",
    policy: "NOT_AVAILABLE",
    syncedDaysAgo: null,
    error: "No marketplace manifest found in the selected folder.",
    folder: "partners",
    plugins: [],
  },
  {
    name: "Studio experiments",
    repository: "demo-author/experiments",
    policy: null,
    syncedDaysAgo: null,
    syncing: true,
    plugins: [],
  },
  {
    name: "Community picks",
    repository: "demo-studio/community",
    policy: "AVAILABLE",
    syncedDaysAgo: null,
    plugins: [],
  },
  {
    name: "Design archive",
    repository: "demo-studio/design",
    ref: "4a0e6bf27bb90a9230fe7e2d4bf25bbe87a3bfad",
    policy: "AVAILABLE",
    syncedDaysAgo: 90,
    plugins: [],
  },
  {
    name: "Workshop",
    repository: workshopRepository,
    rejected,
    policy: null,
    syncedDaysAgo: 0,
    plugins: [
      [
        "Release checklist",
        "Check the release notes against the deployment checklist.",
        undefined,
        ["agents"],
      ],
      ["Sprint recap", "Summarize completed work, risks and open questions."],
    ],
  },
];

function source(catalog: Catalog, index: number): SkillMarketplace {
  return {
    id: `00000000-0000-0000-0000-000019861${String(index).padStart(3, "0")}`,
    kind: "github",
    personal: catalog.policy === null,
    name: catalog.name,
    repository: catalog.repository,
  };
}

export const marketplacePlugins = catalogs.flatMap((catalog, index) =>
  catalog.plugins.map(([name, instructions, policy, unused = []]) => ({
    name: name.toLowerCase().replaceAll(" ", "-"),
    instructions,
    unused,
    policy: policy ?? null,
    defaultPolicy: catalog.policy,
    marketplace: source(catalog, index),
  }))
);

export function demoRevision(ref: string | null) {
  return ref && /^[a-f0-9]{40}$/i.test(ref)
    ? ref
    : "f27428b6c736f25530d9a5bec57527e3279ca819";
}

export function marketplaceExamples(
  skills: Skill[],
  now: number,
  canManagePlugins: boolean
): MarketplaceDetail[] {
  const daysAgo = (days: number) =>
    new Date(now - days * 86400000).toISOString();
  return catalogs.map((catalog, index) => {
    const { id, personal } = source(catalog, index);
    const plugins = skills
      .filter((skill) => skill.marketplace?.id === id)
      .sort((a, b) => a.name.localeCompare(b.name));
    const entries = plugins.map((skill): MarketplaceEntry => {
      const manifest = skill.plugin?.manifest;
      if (!manifest) throw new Error("Marketplace plugin missing its manifest");
      const key = skill.name;
      const unused = manifest.unused_parts;
      return {
        key,
        path: `plugins/${key}`,
        plugin_id: skill.id,
        status: "ok",
        reason: null,
        reason_code: unused.length ? "skills_and_mcp_only" : null,
        unused_parts: unused,
      };
    });
    const synced = catalog.syncedDaysAgo;
    const canManage = personal || canManagePlugins;
    return {
      id,
      name: catalog.name,
      repository: catalog.repository,
      scope: personal ? "personal" : "company",
      folder: catalog.folder ?? null,
      ref: catalog.ref ?? null,
      can_manage: canManage,
      default_installation_policy: catalog.policy,
      created_at: daysAgo(120),
      last_synced_at: synced === null ? null : daysAgo(synced),
      last_synced_revision:
        synced === null ? null : demoRevision(catalog.ref ?? null),
      last_error: catalog.error ?? null,
      syncing: catalog.syncing ?? false,
      sync_on_push: "off",
      login_user:
        !personal && synced !== null
          ? { id: "demo-maintainer", email: "maintainer@example.invalid" }
          : null,
      login_has_github: !personal && synced !== null && !catalog.error,
      plugin_count: plugins.length,
      plugins: plugins.map(({ id, name }) => ({ id, name })),
      entries: [...entries, ...(catalog.rejected ?? [])],
    };
  });
}

export function demoRepository(input: string) {
  const repository = input
    .trim()
    .toLowerCase()
    .replace(/^https?:\/\/github\.com\//, "")
    .replace(/\/$/, "")
    .replace(/\.git$/, "");
  return catalogs.find((catalog) => catalog.repository === repository)
    ?.repository;
}

function normalizeDemoSource(source: MarketplaceSource): MarketplaceSource {
  const ref = source.ref?.trim();
  return {
    repository: demoRepository(source.repository) ?? source.repository,
    folder: source.folder?.trim().replace(/^\/+|\/+$/g, "") || null,
    ref: ref && ref !== "main" ? ref : null,
  };
}

function sameDemoSource(a: MarketplaceSource, b: MarketplaceSource) {
  return (
    a.repository === b.repository && a.folder === b.folder && a.ref === b.ref
  );
}

// The hundreds digit identifies a copy. Odd copies are personal, even copies belong to the company.
// This also lets the read-only file routes resolve the copy without session state.
function copyId(id: string, slot: number) {
  return id.slice(0, -3) + slot + id.slice(-2);
}

export function marketplaceInstance(
  template: MarketplaceDetail,
  source: MarketplaceSource,
  scope: MarketplaceDetail["scope"],
  installed: MarketplaceDetail[]
) {
  if (scope === template.scope && sameDemoSource(template, source))
    return template;
  for (let slot = scope === "personal" ? 1 : 2; slot <= 9; slot += 2) {
    const id = copyId(template.id, slot);
    if (installed.some((row) => row.id === id)) continue;
    return {
      ...template,
      id,
      plugins: template.plugins.map((plugin) => ({
        ...plugin,
        id: copyId(plugin.id, slot),
      })),
      entries: template.entries.map((entry) => ({
        ...entry,
        plugin_id: entry.plugin_id && copyId(entry.plugin_id, slot),
      })),
    };
  }
  throw new Error("Remove another copy of this demo repository first.");
}

export function exampleInstallation(
  personal: boolean,
  policy: SkillInstallationPolicy | null
) {
  const required = policy === "REQUIRED";
  const unavailable = policy === "NOT_AVAILABLE";
  return {
    is_personal: personal,
    enabled: personal || required || policy === "DEFAULT",
    required_for_user: required,
    is_available: !unavailable,
    unavailable_reason: unavailable
      ? "Disabled in the organization library."
      : null,
  };
}

export function marketplacePluginCopy<T extends Skill>(
  catalog: T[],
  id: string,
  defaultPolicy?: MarketplaceDetail["default_installation_policy"]
): T | undefined {
  const slot = Number(id.at(-3));
  const plugin = catalog.find(
    (item) => (slot ? copyId(item.id, slot) : item.id) === id
  );
  if (!plugin?.marketplace) return slot ? undefined : plugin;
  const personal = slot ? slot % 2 === 1 : plugin.marketplace.personal;
  const inherited = personal
    ? null
    : (defaultPolicy ?? plugin.default_installation_policy ?? "AVAILABLE");
  const policy = personal ? null : (plugin.installation_policy ?? inherited);
  return {
    ...plugin,
    id,
    ...exampleInstallation(personal, policy),
    default_installation_policy: inherited,
    installation_policy: personal ? null : plugin.installation_policy,
    marketplace: {
      ...plugin.marketplace,
      id: copyId(plugin.marketplace.id, slot),
      personal,
    },
    current_version_id: slot
      ? "dev-version-" + id.slice(-3)
      : plugin.current_version_id,
    published_version_number: personal ? null : plugin.current_version_number,
    public_permission: personal ? null : "VIEWER",
  };
}

export function marketplacePreviewExample(
  source: MarketplaceSource,
  template: MarketplaceDetail,
  installed: MarketplaceDetail[],
  plugins: Skill[]
): MarketplacePreview {
  const normalized = normalizeDemoSource(source);
  const existing = installed.filter((row) => sameDemoSource(row, normalized));
  const failed =
    normalized.ref === "missing" ||
    (template.last_error && !template.last_synced_at);
  return {
    ...normalized,
    name: failed ? null : template.name,
    status: failed ? "failed" : "complete",
    revision: demoRevision(normalized.ref),
    reason: failed
      ? (template.last_error ?? "No marketplace manifest found at this ref.")
      : null,
    added_personal: existing.some((row) => row.scope === "personal"),
    added_company: existing.some((row) => row.scope === "company"),
    entries: failed
      ? []
      : template.entries.map((entry, index) => {
          const plugin = plugins.find(
            (item) => item.id === entry.plugin_id
          )?.plugin;
          const deferred =
            template.repository === workshopRepository && index === 1;
          return {
            ...entry,
            status: deferred ? "checked_during_sync" : entry.status,
            source: deferred ? "demo-studio/sprint-recap" : null,
            description: plugin?.manifest?.description ?? null,
            version: plugin?.manifest?.version ?? null,
            skills: deferred ? [] : (plugin?.skills ?? []),
            needs: plugin?.needs ?? [],
            warnings: deferred
              ? ["This entry uses a separate repository."]
              : [],
          };
        }),
  };
}
