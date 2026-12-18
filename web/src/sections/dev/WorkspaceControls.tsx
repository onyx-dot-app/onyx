import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Dropdown, Divider, LineItemButton } from "@opal/components";
import { ContentAction, Section, toast } from "@opal/layouts";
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
type Preset = WorkspaceSeedRequest["preset"];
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
  after: WorkspaceSeedState
) {
  const { pathname, searchParams } = url;
  const market = searchParams.get(CUSTOMIZE_SUBVIEW_PARAMS.marketplaces);
  const panel = pathname === pluginsHref("admin") ? "admin" : "customize";
  if (
    pathname === pluginsHref(panel) &&
    isFixtureId(market) &&
    before.profiles.plugins &&
    !after.profiles.plugins
  )
    return marketplacesHref(panel);
  const chat = searchParams.get(SEARCH_PARAM_NAMES.CHAT_ID);
  const tracksChat = (state: WorkspaceSeedState, id: string) =>
    Object.values(state.run_chats).includes(id) ||
    state.mock_chats.includes(id) ||
    state.ids.project_chats?.includes(id);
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
  if (!target) return;
  if (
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
}: Pick<ReturnType<typeof useWorkspace>, "change" | "saving"> & {
  state: WorkspaceSeedState;
}) {
  const t = useTranslations("devMode");
  const [preset, setPreset] = useState<Preset>("populated");
  const path = usePathname();
  const params = useSearchParams();
  const nav = useNavigation();
  const { mutate } = useSWRConfig();
  const { refreshChatSessions } = useChatSessions();
  const relevant: (keyof typeof icons)[] = pageCollections(
    path,
    params.has(SEARCH_PARAM_NAMES.AGENT_ID)
  );
  if (path.startsWith("/admin") || path.startsWith("/ee/admin"))
    relevant.push("admin");
  async function apply(scope: WorkspaceSeedRequest["scope"], clear: boolean) {
    try {
      await change(
        { scope, action: clear ? "clear" : "seed", preset },
        (next) => {
          const dest = destinationAfterChange(
            new URL(window.location.href),
            state,
            next
          );
          if (dest) nav.go(dest, { replace: true });
          if (next.gallery.kept)
            toast.info(t("kept", { count: next.gallery.kept }));
        }
      );
    } catch {
      toast.error(t("seedFailed"));
      return;
    }
    const affected = [
      SWR_KEYS.userProjects,
      SWR_KEYS.agents,
      SWR_KEYS.userSkills,
      SWR_KEYS.integrations,
      SWR_KEYS.agentIntegrationCatalog,
    ];
    await Promise.allSettled([
      refreshChatSessions(),
      ...affected.map((key) => mutate(key)),
    ]);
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
                    onSelect: () => apply("all", false),
                  },
                  {
                    kind: "action",
                    id: "clear",
                    title: t("reset"),
                    icon: SvgTrash,
                    danger: true,
                    disabled:
                      saving ||
                      (!Object.keys(state.profiles).length &&
                        !state.mock_chats.length),
                    onSelect: () => apply("all", true),
                  },
                ]}
              />
            </Dropdown>
          </Section>
        }
      />
      {relevant.map((scope) => {
        const active = state.profiles[scope];
        const name = t(scope === "admin" ? "adminData" : scope);
        const clear = preset === "empty" || active === preset;
        return (
          <LineItemButton
            key={scope}
            icon={icons[scope]}
            title={t(clear ? "clear" : "populate", { name })}
            font="main-ui-body"
            disabled={
              saving ||
              (clear &&
                !active &&
                !(scope === "chats" && state.mock_chats.length))
            }
            rightChildren={
              clear ? (
                <SvgTrash className="size-4 stroke-text-03" />
              ) : active ? (
                <SvgRefreshCw className="size-4 stroke-text-03" />
              ) : (
                <SvgPlus className="size-4 stroke-text-03" />
              )
            }
            onClick={() => apply(scope, clear)}
          />
        );
      })}
    </>
  );
}
