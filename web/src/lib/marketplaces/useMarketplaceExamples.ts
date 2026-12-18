"use client";

import { FetchError } from "@/lib/fetcher";
import { useEffect, useMemo, useState } from "react";
import {
  demoRepository,
  marketplaceExamples,
  marketplaceInstance,
  marketplacePluginCopy,
  normalizeDemoSource,
  marketplacePreviewExample,
  workshopRepository,
} from "@/lib/dev/marketplaceExamples";
import type { Skill } from "@/lib/skills/types";
import type {
  MarketplaceCreateRequest,
  MarketplaceDetail,
  MarketplaceLoginUser,
  MarketplaceSource,
} from "./types";

export function useMarketplaceExamples(
  catalog: Skill[],
  now: number,
  canManage: boolean,
  enabled: boolean,
  userId: string | undefined
) {
  const templates = useMemo(
    () => marketplaceExamples(catalog, now, canManage),
    [catalog, now, canManage]
  );
  const session = enabled ? (userId ?? "anonymous") : null;
  const [state, setState] = useState<{
    session: string | null;
    edits: Map<string, MarketplaceDetail | null>;
  }>({ session, edits: new Map() });
  if (state.session !== session) setState({ session, edits: new Map() });

  useEffect(() => {
    if (![...state.edits.values()].some((row) => row?.syncing)) return;
    const timer = setTimeout(() => {
      setState((current) => {
        if (current.session !== session) return current;
        const edits = new Map(current.edits);
        for (const [id, row] of edits) {
          if (!row?.syncing) continue;
          edits.set(id, {
            ...row,
            syncing: false,
            last_synced_at: new Date().toISOString(),
            last_synced_revision:
              row.ref && /^[a-f0-9]{40}$/i.test(row.ref)
                ? row.ref
                : "f27428b6c736f25530d9a5bec57527e3279ca819",
            last_error: null,
          });
        }
        return { session, edits };
      });
    }, 800);
    return () => clearTimeout(timer);
  }, [session, state.edits]);

  return useMemo(() => {
    const defaults = new Map(
      templates
        .filter((row) => row.repository !== workshopRepository)
        .map((row) => [row.id, row])
    );
    const rows = new Map(defaults);
    for (const [id, row] of state.edits) {
      if (row) rows.set(id, row);
      else rows.delete(id);
    }
    const marketplaces = Array.from(rows.values(), (row) => ({
      ...row,
      can_manage: row.scope === "personal" || canManage,
    }));
    const plugins = catalog.filter((plugin) => !plugin.marketplace);
    for (const row of marketplaces) {
      for (const { id } of row.plugins) {
        const plugin = marketplacePluginCopy(catalog, id);
        if (!plugin?.marketplace) continue;
        const personal = row.scope === "personal";
        const policy = personal
          ? null
          : (plugin.installation_policy ?? row.default_installation_policy);
        plugins.push({
          ...plugin,
          is_personal: personal,
          default_installation_policy: row.default_installation_policy,
          enabled: personal || policy === "REQUIRED" || policy === "DEFAULT",
          required_for_user: policy === "REQUIRED",
          is_available: policy !== "NOT_AVAILABLE",
          unavailable_reason:
            policy === "NOT_AVAILABLE"
              ? "Disabled in the organization library."
              : null,
        });
      }
    }
    function save(id: string, row: MarketplaceDetail | null) {
      setState((current) =>
        current.session === session
          ? { ...current, edits: new Map(current.edits).set(id, row) }
          : current
      );
    }
    function editable(id: string) {
      const row = marketplaces.find((item) => item.id === id);
      if (!row?.can_manage) throw new Error("This marketplace is read-only.");
      return row;
    }
    function templateFor(source: MarketplaceSource) {
      const repository = demoRepository(source.repository);
      const template = templates.find((item) => item.repository === repository);
      if (!template) throw new Error("Unknown example repository.");
      if (source.ref?.trim() === "rate-limited") {
        const info = {
          error_code: "RATE_LIMITED",
          detail: "GitHub's API rate limit has been reached.",
          reset_at: new Date(Date.now() + 3600000).toISOString(),
        };
        throw new FetchError(info.detail, 429, info);
      }
      return template;
    }
    const marketplaceDemo = enabled
      ? {
          reseed(reset: boolean) {
            setState((current) => {
              if (current.session !== session) return current;
              const edits = new Map(current.edits);
              if (reset) edits.clear();
              else for (const [id, row] of edits) if (!row) edits.delete(id);
              return { session, edits };
            });
            const removed = new Set<string>();
            if (reset) {
              for (const row of marketplaces) {
                if (defaults.has(row.id)) continue;
                removed.add(row.id);
                for (const plugin of row.plugins) removed.add(plugin.id);
              }
            }
            return removed;
          },
          preview(source: MarketplaceSource) {
            return marketplacePreviewExample(
              source,
              templateFor(source),
              marketplaces,
              catalog
            );
          },
          create(request: MarketplaceCreateRequest) {
            const template = templateFor(request);
            if (request.scope === "company" && !canManage)
              throw new Error("This marketplace is read-only.");
            const preview = marketplacePreviewExample(
              request,
              template,
              marketplaces,
              catalog
            );
            if (preview.status === "failed")
              throw new Error(preview.reason ?? "Preview failed.");
            if (
              preview.added_company ||
              (preview.added_personal && request.scope === "personal")
            )
              throw new Error("This marketplace has already been added.");
            const source = normalizeDemoSource(request);
            const row: MarketplaceDetail = {
              ...marketplaceInstance(
                template,
                source,
                request.scope,
                marketplaces
              ),
              ...request,
              ...source,
              name: template.name,
              can_manage: true,
              created_at: new Date().toISOString(),
              last_synced_at: null,
              last_synced_revision: null,
              repository: template.repository,
              syncing: true,
              last_error: null,
            };
            save(row.id, row);
            return row;
          },
          sync(id: string, login?: MarketplaceLoginUser) {
            const row = editable(id);
            const next = {
              ...row,
              syncing: true,
              last_error: null,
              login_user: login ?? row.login_user,
              login_has_github: !!login || row.login_has_github,
            };
            save(id, next);
            return next;
          },
          access(
            id: string,
            policy: MarketplaceDetail["default_installation_policy"]
          ) {
            const next = {
              ...editable(id),
              default_installation_policy: policy,
            };
            save(id, next);
            return next;
          },
          remove(id: string) {
            editable(id);
            save(id, null);
          },
        }
      : undefined;
    return { marketplaces, plugins, marketplaceDemo };
  }, [catalog, templates, state, session, enabled, canManage]);
}
