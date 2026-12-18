import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { SvgPlus, SvgTrash } from "@opal/icons";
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
  const [category, setCategory] = useState<string>();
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
  const records = state.records.filter(
    (row) =>
      relevant.includes(row.scope) &&
      (row.scope !== "automations" ||
        !isFixtureId(path.split("/").at(-1)) ||
        path === scheduledTaskHref(row.id))
  );
  const categories = Array.from(new Set(records.map((row) => row.category)));
  const selected =
    category && categories.includes(category) ? category : categories[0];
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
    <Section
      height="fit"
      alignItems="stretch"
      gap={2}
      padding={[3, 0, 0, 0]}
      className="border-t border-border-01"
    >
      <Text font="main-content-emphasis">{t("workspace")}</Text>
      <Text as="p" font="secondary-body" color="text-03">
        {t("safe")}
      </Text>
      <Section height="fit" flexDirection="row" wrap gap={1}>
        {presets.map((p) => (
          <Button
            key={p}
            size="sm"
            prominence={preset === p ? "primary" : "tertiary"}
            aria-pressed={preset === p}
            onClick={() => setPreset(p)}
          >
            {t(p)}
          </Button>
        ))}
      </Section>
      {relevant.map((scope) => {
        const active = !!state.profiles[scope];
        const name = t(scope === "admin" ? "adminData" : scope);
        return (
          <Section key={scope} height="fit" flexDirection="row" gap={1}>
            <Section height="fit" className="min-w-0 flex-1">
              <Button
                width="full"
                size="md"
                disabled={saving || (preset === "empty" && !active)}
                icon={preset === "empty" ? SvgTrash : SvgPlus}
                prominence="secondary"
                onClick={() => apply(scope, preset === "empty")}
              >
                {preset === "empty"
                  ? t("clear", { name })
                  : t("populate", { name })}
              </Button>
            </Section>
            {active && preset !== "empty" && (
              <Button
                size="md"
                icon={SvgTrash}
                disabled={saving}
                aria-label={t("clear", { name })}
                onClick={() => apply(scope, true)}
              />
            )}
          </Section>
        );
      })}
      <Section height="fit" flexDirection="row" gap={1}>
        {preset !== "empty" && (
          <Button
            size="sm"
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
      {records.length > 0 && (
        <>
          <Text font="main-content-emphasis">{t("simulation")}</Text>
          {categories.length > 1 && (
            <Section height="fit" flexDirection="row" wrap gap={1}>
              {categories.map((name) => (
                <Button
                  key={name}
                  size="sm"
                  aria-pressed={name === selected}
                  prominence={name === selected ? "primary" : "tertiary"}
                  onClick={() => setCategory(name)}
                >
                  {name}
                </Button>
              ))}
            </Section>
          )}
          {records
            .filter((row) => row.category === selected)
            .map((row) => (
              <Section
                height="fit"
                alignItems="stretch"
                key={row.id}
                padding={2}
                gap={1}
                className="rounded-12 bg-background-tint-01"
              >
                {row.scope === "automations" &&
                path !== scheduledTaskHref(row.id) ? (
                  <Button
                    size="sm"
                    prominence="tertiary"
                    onClick={() => nav.go(scheduledTaskHref(row.id))}
                  >
                    {row.title}
                  </Button>
                ) : (
                  <Text as="p" font="main-content-emphasis">
                    {row.title}
                  </Text>
                )}
                <Text as="p" font="secondary-body" color="text-03">
                  {row.detail}
                </Text>
                {row.state && (
                  <Text as="p" font="secondary-body">
                    {row.state}
                  </Text>
                )}
                {row.actions.length > 0 && (
                  <Section height="fit" flexDirection="row" wrap gap={1}>
                    {row.actions.map((action) => (
                      <Button
                        key={action}
                        size="sm"
                        disabled={saving}
                        onClick={() =>
                          change({ id: row.id, action }).catch(() =>
                            toast.error(t("seedFailed"))
                          )
                        }
                      >
                        {t(`actions.${action}`)}
                      </Button>
                    ))}
                  </Section>
                )}
              </Section>
            ))}
          {state.history.slice(0, 3).map((event, index) => (
            <Text key={index} as="p" font="secondary-body" color="text-03">
              {event}
            </Text>
          ))}
        </>
      )}
    </Section>
  );
}
