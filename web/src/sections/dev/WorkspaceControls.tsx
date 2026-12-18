import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Badge, Button, Dropdown, Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import {
  SvgPlus,
  SvgTrash,
  SvgStackLine,
  SvgActivity,
  SvgChevronDown,
  SvgArrowUpRight,
  SvgPlay,
  SvgRefreshCw,
  SvgShield,
} from "@opal/icons";
import {
  useNavigation,
  useUrlPathname,
  useSearchParams,
} from "@opal/navigation";
import type {
  DemoRecord,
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
import { scheduledTaskHref } from "@/lib/scheduledTasks/paths";
import { SWR_KEYS } from "@/lib/swr-keys";
import { adminDemoCategory } from "./AdminSimulation";
import { listAfterClear, pageCollections } from "./Seeds";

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
  if (
    chat &&
    before.run_chats.includes(chat) &&
    !after.run_chats.includes(chat)
  )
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
  const [selection, setSelection] = useState<{ path: string; id: string }>();
  const path = useUrlPathname();
  const params = useSearchParams();
  const nav = useNavigation();
  const { mutate } = useSWRConfig();
  const { refreshChatSessions } = useChatSessions();
  const relevant: DemoRecord["scope"][] = pageCollections(
    path,
    params.has(SEARCH_PARAM_NAMES.AGENT_ID)
  );
  if (path.startsWith("/admin") || !relevant.length) relevant.push("admin");
  const category = adminDemoCategory(path);
  const records = relevant.flatMap((scope) =>
    state.records.filter(
      (row) =>
        row.scope === scope &&
        (scope !== "admin" || !category || row.category === category) &&
        (scope !== "automations" ||
          !isFixtureId(path.split("/").at(-1)) ||
          path === scheduledTaskHref(row.id))
    )
  );
  const categories = Array.from(new Set(records.map((row) => row.category)));
  const selected =
    (selection?.path === path &&
      records.find((row) => row.id === selection.id)) ||
    records[0];
  const lastEvent =
    selected &&
    state.history.find((event) => event.startsWith(selected.title + " · "));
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
      <Section
        height="fit"
        alignItems="stretch"
        gap={2}
        padding={[3, 0, 0, 0]}
        className="border-t border-border-01"
      >
        <Section
          height="fit"
          flexDirection="row"
          justifyContent="between"
          gap={2}
        >
          <Section height="fit" flexDirection="row" width="fit" gap={2}>
            <SvgStackLine className="size-4 stroke-text-03" />
            <Text font="main-ui-action">{t("workspace")}</Text>
          </Section>
          <Dropdown>
            <Dropdown.Trigger asChild>
              <Button
                rightIcon={SvgChevronDown}
                size="sm"
                prominence="secondary"
              >
                {t(preset)}
              </Button>
            </Dropdown.Trigger>
            <Dropdown.Data
              label={t("workspace")}
              value={preset}
              items={presets.map((value) => ({
                kind: "option",
                value,
                title: t(value),
              }))}
              onSelect={({ value }) =>
                setPreset(presets.find((p) => p === value) ?? "populated")
              }
            />
          </Dropdown>
        </Section>
        {relevant.map((scope) => {
          const active = state.profiles[scope];
          const name = t(scope === "admin" ? "adminData" : scope);
          const clear = preset === "empty";
          return (
            <Section key={scope} height="fit" flexDirection="row" gap={2}>
              <Section height="fit" className="min-w-0 flex-1">
                <Button
                  width="full"
                  size="lg"
                  disabled={saving || (clear && !active)}
                  icon={clear ? SvgTrash : active ? SvgRefreshCw : SvgPlus}
                  variant={clear ? "danger" : "default"}
                  prominence="secondary"
                  onClick={() => apply(scope, clear)}
                >
                  {t(clear ? "clear" : "populate", { name })}
                </Button>
              </Section>
              {active && !clear && (
                <Button
                  size="lg"
                  variant="danger"
                  prominence="tertiary"
                  icon={SvgTrash}
                  tooltip={t("clear", { name })}
                  aria-label={t("clear", { name })}
                  disabled={saving}
                  onClick={() => apply(scope, true)}
                />
              )}
            </Section>
          );
        })}
        <Section
          height="fit"
          flexDirection="row"
          justifyContent="between"
          gap={1}
          wrap
        >
          {preset !== "empty" && (
            <Button
              size="sm"
              prominence="tertiary"
              variant="action"
              icon={SvgPlus}
              disabled={saving}
              onClick={() => apply("all", false)}
            >
              {t("all")}
            </Button>
          )}
          <Button
            size="sm"
            prominence="tertiary"
            disabled={saving || !Object.keys(state.profiles).length}
            onClick={() => apply("all", true)}
          >
            {t("reset")}
          </Button>
        </Section>
      </Section>
      {selected && (
        <Section
          height="fit"
          alignItems="stretch"
          gap={3}
          padding={3}
          className="rounded-12 bg-background-tint-01 border border-border-01"
        >
          <Section
            height="fit"
            flexDirection="row"
            justifyContent="between"
            gap={2}
            wrap
          >
            <Section height="fit" flexDirection="row" width="fit" gap={2}>
              <SvgActivity className="size-4 stroke-theme-blue-05" />
              <Text font="main-ui-action">{t("simulation")}</Text>
            </Section>
            {selected.state && (
              <Badge
                size={5}
                title={selected.state}
                color={stateColor(selected.state)}
              />
            )}
          </Section>
          <Section
            height="fit"
            flexDirection="row"
            justifyContent="start"
            gap={1}
          >
            {records.length > 1 ? (
              <Dropdown>
                <Dropdown.Trigger asChild>
                  <Button
                    size="md"
                    prominence="secondary"
                    rightIcon={SvgChevronDown}
                  >
                    {selected.title}
                  </Button>
                </Dropdown.Trigger>
                <Dropdown.Data
                  label={t("simulation")}
                  value={selected.id}
                  items={categories.map((category) => ({
                    kind: "group",
                    title: category,
                    items: records
                      .filter((row) => row.category === category)
                      .map((row) => ({
                        kind: "option",
                        value: row.id,
                        title: row.title,
                        info: row.state || undefined,
                      })),
                  }))}
                  onSelect={({ value }) => setSelection({ path, id: value })}
                />
              </Dropdown>
            ) : (
              <Text font="main-content-emphasis">{selected.title}</Text>
            )}
            {selected.scope === "automations" &&
              path !== scheduledTaskHref(selected.id) && (
                <Button
                  size="sm"
                  prominence="tertiary"
                  icon={SvgArrowUpRight}
                  aria-label={selected.title}
                  tooltip={selected.title}
                  onClick={() => nav.go(scheduledTaskHref(selected.id))}
                />
              )}
          </Section>
          {selected.scope !== "automations" && (
            <Text as="p" font="secondary-body" color="text-03">
              {selected.detail}
            </Text>
          )}
          {selected.actions.length > 0 && (
            <Section
              height="fit"
              flexDirection="row"
              justifyContent="start"
              gap={2}
              wrap
            >
              {selected.actions.map((action, index) => (
                <Button
                  key={action}
                  size="md"
                  disabled={saving}
                  icon={
                    action === "run"
                      ? SvgPlay
                      : action === "retry"
                        ? SvgRefreshCw
                        : undefined
                  }
                  variant={index === 0 ? "action" : "default"}
                  prominence={index === 0 ? "primary" : "secondary"}
                  onClick={() =>
                    change({ id: selected.id, action }).catch(() =>
                      toast.error(t("seedFailed"))
                    )
                  }
                >
                  {t(`actions.${action}`)}
                </Button>
              ))}
            </Section>
          )}
          {lastEvent && (
            <Text
              as="p"
              font="secondary-mono"
              color="text-03"
              wordWrap="wrap-anywhere"
            >
              {lastEvent}
            </Text>
          )}
        </Section>
      )}
      {relevant.some(
        (scope) => scope === "admin" || scope === "automations"
      ) && (
        <Section
          height="fit"
          flexDirection="row"
          justifyContent="start"
          alignItems="start"
          gap={2}
        >
          <SvgShield className="size-4 shrink-0 stroke-text-03" />
          <Text as="p" font="secondary-body" color="text-03">
            {t("safe")}
          </Text>
        </Section>
      )}
    </>
  );
}

function stateColor(state: string) {
  if (
    [
      "Succeeded",
      "Connected",
      "Indexed",
      "Installed",
      "Published",
      "Updated",
    ].includes(state)
  )
    return "success";
  if (["Failed", "Index failed", "Expired", "Rejected"].includes(state))
    return "error";
  if (["Queued", "Running", "Indexing"].includes(state)) return "info";
  if (
    ["Awaiting approval", "Pending review", "Changes requested"].includes(state)
  )
    return "pending";
  return "default";
}
