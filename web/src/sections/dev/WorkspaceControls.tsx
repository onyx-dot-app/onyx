import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  Button,
  Dropdown,
  Divider,
  InputCheckbox,
  Text,
} from "@opal/components";
import { ContentAction, InputHorizontal, Section, toast } from "@opal/layouts";
import {
  SvgPlus,
  SvgTrash,
  SvgChevronDown,
  SvgMoreHorizontal,
  SvgAgent,
  SvgCalendar,
  SvgBookOpen,
  SvgPackage,
  SvgShield,
  SvgPlug,
  SvgMessageCircle,
  SvgFolder,
  SvgRefreshCw,
} from "@opal/icons";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import type {
  WorkspaceSeedRequest,
  WorkspaceSeedState,
} from "@onyx-ai/shared/api";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import useChatSessions from "@/hooks/useChatSessions";
import {
  CUSTOMIZE_SUBVIEW_PARAMS,
  marketplacesHref,
  pluginsHref,
} from "@/lib/customize/paths";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import type { useWorkspace } from "@/lib/dev/workspace";
import { useRefreshIntegrationLists } from "@/lib/integrations/hooks";
import { fetchErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { listAfterClear, pageCollections } from "./Seeds";

const icons = {
  agents: SvgAgent,
  chats: SvgMessageCircle,
  projects: SvgFolder,
  admin: SvgShield,
  integrations: SvgPlug,
  plugins: SvgPackage,
  skills: SvgBookOpen,
  automations: SvgCalendar,
};
// SAFETY: This local literal has exactly the enumerable keys listed above.
const collections = Object.keys(icons) as (keyof typeof icons)[];
type Scope = WorkspaceSeedRequest["scope"];
type Preset = WorkspaceSeedRequest["preset"];
const workspaceTitles = {
  seed: "all",
  clear: "reset",
  reset: "resetAll",
} as const;
const scopeTitles = {
  seed: "populate",
  clear: "clear",
  reset: "resetScope",
} as const;
const presets = [
  "populated",
  "large",
  "degraded",
  "restricted",
  "empty",
] as const;

// Only IDs that were removed by this request should send a developer away
// from a detail they opened while a seed was running.
export function destinationAfterChange(
  url: URL,
  before: WorkspaceSeedState,
  after: WorkspaceSeedState,
  removed?: ReadonlySet<string>
) {
  const { pathname, searchParams } = url;
  const market = searchParams.get(CUSTOMIZE_SUBVIEW_PARAMS.marketplaces);
  const panel = pathname === pluginsHref("admin") ? "admin" : "customize";
  if (
    pathname === pluginsHref(panel) &&
    market &&
    isFixtureId(market) &&
    (removed?.has(market) ||
      (before.profiles.plugins && !after.profiles.plugins))
  )
    return marketplacesHref(panel);
  const chat = searchParams.get(SEARCH_PARAM_NAMES.CHAT_ID);
  const tracksChat = (state: WorkspaceSeedState, id: string) =>
    Object.values(state.run_chats).includes(id) ||
    state.runs.some((run) => run.chat_session_id === id) ||
    state.mock_chats.includes(id) ||
    state.ids.project_chats?.includes(id);
  if (chat && after.retained?.chats?.includes(chat)) return;
  if (chat && tracksChat(before, chat) && !tracksChat(after, chat))
    return "/app";
  const key =
    chat && pathname === "/app"
      ? "chats"
      : pathname.startsWith("/admin/plugins")
        ? "plugins"
        : pageCollections(
            pathname,
            searchParams.has(SEARCH_PARAM_NAMES.AGENT_ID)
          )[0];
  const scope =
    pathname === "/app" &&
    !chat &&
    searchParams.has(SEARCH_PARAM_NAMES.PROJECT_ID)
      ? "projects"
      : key;
  if (!scope) return;
  const target =
    pathname === "/app"
      ? (chat ??
        searchParams.get(SEARCH_PARAM_NAMES.PROJECT_ID) ??
        searchParams.get(SEARCH_PARAM_NAMES.AGENT_ID))
      : pathname
          .split("/")
          .find(
            (part) => isFixtureId(part) || before.ids[scope]?.includes(part)
          );
  if (!target || after.retained?.[scope]?.includes(target)) return;
  if (
    removed?.has(target) ||
    (before.ids[scope]?.includes(target) &&
      !after.ids[scope]?.includes(target)) ||
    (isFixtureId(target) && before.profiles[scope] && !after.profiles[scope]) ||
    (chat?.startsWith("dev-chat-") &&
      before.profiles.projects &&
      !after.profiles.projects)
  )
    return listAfterClear(pathname);
}

export default function WorkspaceControls({
  state,
  change,
  saving,
  reseedMarketplaces,
}: Pick<ReturnType<typeof useWorkspace>, "change" | "saving"> & {
  state: WorkspaceSeedState;
  reseedMarketplaces?: (reset: boolean) => ReadonlySet<string>;
}) {
  const t = useTranslations("devMode");
  const locale = useLocale();
  const [preset, setPreset] = useState<Preset>("populated");
  const [pending, setPending] = useState<WorkspaceSeedRequest | null>(null);
  const path = usePathname();
  const params = useSearchParams();
  const nav = useNavigation();
  const { mutate } = useSWRConfig();
  const refreshCatalog = useRefreshIntegrationLists(true);
  const { refreshChatSessions } = useChatSessions();
  const relevant: (keyof typeof icons)[] = pageCollections(
    path,
    params.has(SEARCH_PARAM_NAMES.AGENT_ID)
  );
  if (path.startsWith("/admin") || path.startsWith("/ee/admin"))
    relevant.push("admin");
  const name = (scope: keyof typeof icons) =>
    t(scope === "admin" ? "adminData" : scope);
  const titleFor = (scope: keyof typeof icons) => {
    const label = name(scope);
    return label.charAt(0).toLocaleUpperCase(locale) + label.slice(1);
  };
  const count = (scope: keyof typeof icons) =>
    scope === "chats"
      ? state.gallery.ids.length + state.mock_chats.length
      : (state.ids[scope]?.length ?? 0);
  const populated = (scope: keyof typeof icons) =>
    !!state.profiles[scope] || count(scope) > 0;
  function affectedScopes(request: WorkspaceSeedRequest) {
    return collections.filter((key) => {
      if (request.scope !== "all" && request.scope !== key) return false;
      if (request.action === "clear") return populated(key);
      if (request.action === "reset") return true;
      return state.profiles[key] && state.profiles[key] !== request.preset;
    });
  }
  function requestChange(scope: Scope, action: WorkspaceSeedRequest["action"]) {
    const request = {
      scope,
      action,
      preset,
      revision: state.revision,
      include_modified: false,
    };
    if (action === "seed" && !affectedScopes(request).length)
      void apply(request);
    else setPending(request);
  }
  async function apply(request: WorkspaceSeedRequest) {
    try {
      await change(request, (next) => {
        let removed: ReadonlySet<string> | undefined;
        if (
          (request.scope === "plugins" || request.scope === "all") &&
          next.profiles.plugins
        ) {
          removed = reseedMarketplaces?.(
            request.action === "reset" ||
              state.profiles.plugins !== next.profiles.plugins
          );
        }
        const dest = destinationAfterChange(
          new URL(window.location.href),
          state,
          next,
          removed
        );
        if (dest) nav.go(dest, { replace: true });
        if (
          (request.scope === "all" || request.scope === "chats") &&
          next.gallery.kept
        )
          toast.info(t("kept", { count: next.gallery.kept }));
      });
    } catch (error) {
      toast.error(fetchErrorDetail(error) ?? t("seedFailed"));
      return;
    }
    const affected = [
      SWR_KEYS.userProjects,
      SWR_KEYS.agents,
      SWR_KEYS.agentIntegrationCatalog,
    ];
    await Promise.allSettled([
      refreshChatSessions(),
      refreshCatalog(),
      ...affected.map((key) => mutate(key)),
      ...(request.scope === "agents" || request.scope === "all"
        ? [
            mutate(
              (key) =>
                typeof key === "string" &&
                [SWR_KEYS.adminAgents, SWR_KEYS.adminPersona].some(
                  (path) => key === path || key.startsWith(path + "?")
                )
            ),
          ]
        : []),
    ]);
  }
  if (pending && pending.revision === state.revision) {
    const clear = pending.action === "clear";
    const affected = affectedScopes(pending);
    const { scope, action } = pending;
    const title =
      scope === "all"
        ? t(workspaceTitles[action])
        : t(scopeTitles[action], { name: name(scope) });
    return (
      <>
        <Divider />
        <ContentAction
          title={title}
          font="main-content-emphasis"
          description={
            clear
              ? t("clearHelp")
              : t("resetHelp", { preset: t(pending.preset) })
          }
        />
        {affected.map((scope) => (
          <ContentAction
            key={scope}
            icon={icons[scope]}
            title={titleFor(scope)}
            font="main-ui-body"
            padding={1}
            rightChildren={
              count(scope) > 0 ? (
                <Text font="secondary-body" color="text-03">
                  {String(count(scope))}
                </Text>
              ) : null
            }
          />
        ))}
        {pending.action !== "seed" &&
          affected.includes("chats") &&
          state.gallery.ids.length > 0 && (
            <InputHorizontal
              withLabel
              title={t("includeRenamed")}
              description={t("renameHelp")}
            >
              <InputCheckbox
                aria-label={t("includeRenamed")}
                checked={pending.include_modified}
                onCheckedChange={(checked) =>
                  setPending({ ...pending, include_modified: checked })
                }
              />
            </InputHorizontal>
          )}
        <Section
          flexDirection="row"
          justifyContent="end"
          height="fit"
          padding={2}
          gap={1}
        >
          <Button prominence="tertiary" onClick={() => setPending(null)}>
            {t("actions.cancel")}
          </Button>
          <Button
            variant={clear ? "danger" : "action"}
            disabled={saving}
            onClick={() => {
              setPending(null);
              void apply(pending);
            }}
          >
            {t("confirm")}
          </Button>
        </Section>
      </>
    );
  }
  return (
    <>
      <Divider />
      <ContentAction
        font="secondary-body"
        title={t("demoData")}
        rightChildren={
          <Section width="fit" height="fit" flexDirection="row" gap={0}>
            <Dropdown>
              <Dropdown.Trigger asChild>
                <Button
                  rightIcon={SvgChevronDown}
                  size="md"
                  prominence="tertiary"
                >
                  {t(preset)}
                </Button>
              </Dropdown.Trigger>
              <Dropdown.Data
                label={t("demoData")}
                value={preset}
                items={presets.map((value) => ({
                  kind: "option",
                  value,
                  title: t(value),
                }))}
                onSelect={({ value }) => {
                  const next = presets.find((p) => p === value);
                  if (next) setPreset(next);
                }}
              />
            </Dropdown>
            <Dropdown>
              <Dropdown.Trigger asChild>
                <Button
                  icon={SvgMoreHorizontal}
                  prominence="tertiary"
                  size="md"
                  aria-label={t("workspace")}
                  tooltip={t("workspace")}
                />
              </Dropdown.Trigger>
              <Dropdown.Data
                label={t("workspace")}
                items={[
                  {
                    kind: "action",
                    id: "seed",
                    title: t("all"),
                    icon: SvgPlus,
                    disabled: saving || preset === "empty",
                    onSelect: () => requestChange("all", "seed"),
                  },
                  {
                    kind: "action",
                    id: "reset",
                    title: t("resetAll"),
                    icon: SvgRefreshCw,
                    disabled:
                      saving ||
                      preset === "empty" ||
                      !collections.some(populated),
                    onSelect: () => requestChange("all", "reset"),
                  },
                  {
                    kind: "action",
                    id: "clear",
                    title: t("reset"),
                    icon: SvgTrash,
                    danger: true,
                    disabled: saving || !collections.some(populated),
                    onSelect: () => requestChange("all", "clear"),
                  },
                ]}
              />
            </Dropdown>
          </Section>
        }
      />
      {relevant.map((scope) => {
        const label = { name: name(scope) };
        const active = populated(scope);
        return (
          <ContentAction
            key={scope}
            icon={icons[scope]}
            title={titleFor(scope)}
            font="main-ui-body"
            rightChildren={
              <Section width="fit" height="fit" flexDirection="row" gap={0}>
                {preset !== "empty" && (
                  <Button
                    icon={SvgPlus}
                    size="md"
                    prominence="tertiary"
                    disabled={saving}
                    aria-label={t("populate", label)}
                    tooltip={t("populate", label)}
                    onClick={() => requestChange(scope, "seed")}
                  />
                )}
                {active && preset !== "empty" && (
                  <Button
                    icon={SvgRefreshCw}
                    size="md"
                    prominence="tertiary"
                    disabled={saving}
                    aria-label={t("resetScope", label)}
                    tooltip={t("resetScope", label)}
                    onClick={() => requestChange(scope, "reset")}
                  />
                )}
                {(active || preset === "empty") && (
                  <Button
                    icon={SvgTrash}
                    size="md"
                    prominence="tertiary"
                    disabled={saving || !active}
                    aria-label={t("clear", label)}
                    tooltip={t("clear", label)}
                    onClick={() => requestChange(scope, "clear")}
                  />
                )}
              </Section>
            }
          />
        );
      })}
    </>
  );
}
