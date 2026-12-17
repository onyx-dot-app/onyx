import { CUSTOMIZE_TABS, customizeTabHref } from "@/lib/customize/paths";
import type { SeedState } from "@onyx-ai/shared/api";
import { startTransition, useState } from "react";
import useSWR from "swr";
import { toast } from "@opal/layouts";
import { SWR_KEYS } from "@/lib/swr-keys";
import { errorHandlingFetcher } from "@/lib/fetcher";
import useChatSessions from "@/hooks/useChatSessions";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useTranslations } from "next-intl";
import {
  useNavigation,
  useUrlPathname,
  useSearchParams,
} from "@opal/navigation";
import { Button, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgPlus, SvgTrash } from "@opal/icons";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import type {
  Collection as LocalCollection,
  useExamples,
} from "@/lib/dev/hooks";

type Collection = LocalCollection | "chats";
const collections: Collection[] = [
  "chats",
  "projects",
  "agents",
  "automations",
  "skills",
  "integrations",
  "plugins",
];

export function pageCollections(path: string, agent: boolean): Collection[] {
  if (path.startsWith("/app/automations")) return ["automations"];
  if (path.startsWith("/app/agents") || agent) return ["agents"];
  if (path.startsWith("/app/customize")) {
    const sections: Collection[] = [...CUSTOMIZE_TABS];
    return sections.sort(
      (a, b) => Number(path.includes("/" + b)) - Number(path.includes("/" + a))
    );
  }
  if (path === "/app") return ["chats", "projects"];
  return [];
}

export function listAfterClear(path: string) {
  const tab = CUSTOMIZE_TABS.find((key) =>
    path.startsWith(customizeTabHref(key) + "/")
  );
  if (tab) return customizeTabHref(tab);
  return path.startsWith("/app/automations") ? "/app/automations" : "/app";
}

export function SeedControls({
  data,
  enabled: local,
  setEnabled,
}: ReturnType<typeof useExamples>) {
  const t = useTranslations("devMode");
  const path = useUrlPathname();
  const params = useSearchParams();
  const navigation = useNavigation();
  const relevant = pageCollections(
    path,
    params.has(SEARCH_PARAM_NAMES.AGENT_ID)
  );
  const {
    data: gallery,
    mutate,
    isLoading,
  } = useSWR<SeedState>(
    relevant.length ? SWR_KEYS.devChats : null,
    errorHandlingFetcher,
    { shouldRetryOnError: false }
  );
  const { refreshChatSessions } = useChatSessions();
  const [saving, setSaving] = useState(false);
  const persisted = !!gallery && gallery.ids.length > gallery.kept;
  const enabled: Collection[] = persisted ? [...local, "chats"] : local;
  if (!relevant.length) return null;
  async function update(next: Collection[]) {
    if (saving) return;
    const seed = next.includes("chats");
    let cleared: string[] = [];
    if (gallery && seed !== persisted) {
      setSaving(true);
      try {
        const res = await fetch(
          SWR_KEYS.devChats + (seed ? "/seed" : "/clear"),
          { method: "POST" }
        );
        if (!res.ok) throw new Error(res.statusText);
        const result: SeedState = await res.json();
        await mutate(result, { revalidate: false });
        cleared = gallery.ids.filter((id) => !result.ids.includes(id));
        await refreshChatSessions();
        if (result.kept) toast.info(t("kept", { count: result.kept }));
      } catch {
        toast.error(t("seedFailed"));
        return;
      } finally {
        setSaving(false);
      }
    }
    // The user may have opened another detail while the gallery request ran.
    const { pathname, searchParams } = new URL(window.location.href);
    const target =
      pathname.split("/").find(isFixtureId) ??
      searchParams.get(SEARCH_PARAM_NAMES.CHAT_ID) ??
      searchParams.get(SEARCH_PARAM_NAMES.PROJECT_ID) ??
      searchParams.get(SEARCH_PARAM_NAMES.AGENT_ID) ??
      "";
    const leavingDetail =
      cleared.includes(target) ||
      local.some(
        (key) =>
          !next.includes(key) &&
          data[key].some(
            (row) =>
              String(row.id) === target ||
              ("chat_sessions" in row &&
                row.chat_sessions.some((chat) => chat.id === target))
          )
      );
    // Commit the route and the removal together so the detail never loses its data.
    startTransition(() => {
      if (leavingDetail)
        navigation.go(listAfterClear(pathname), { replace: true });
      setEnabled(next.filter((key) => key !== "chats"));
    });
  }
  return (
    <Section
      height="fit"
      gap={2}
      padding={[3, 0, 0, 0]}
      className="border-t border-border-01"
    >
      {gallery && relevant.includes("chats") && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("stored")}
        </Text>
      )}
      {relevant.map((key) => {
        if (key === "chats" && !gallery) return null;
        const active = enabled.includes(key);
        return (
          <Button
            key={key}
            disabled={saving}
            width="full"
            size="md"
            prominence="secondary"
            icon={active ? SvgTrash : SvgPlus}
            onClick={() =>
              update(
                active ? enabled.filter((k) => k !== key) : [...enabled, key]
              )
            }
          >
            {t(active ? "clear" : "seed", {
              name: t(key),
              count: key === "chats" ? (gallery?.total ?? 0) : data[key].length,
            })}
          </Button>
        );
      })}
      <Section height="fit" flexDirection="row" gap={2}>
        <Button
          size="sm"
          prominence="tertiary"
          disabled={
            saving ||
            isLoading ||
            enabled.length === collections.length - Number(!gallery)
          }
          onClick={() => update(collections)}
        >
          {t("all")}
        </Button>
        <Button
          size="sm"
          prominence="tertiary"
          disabled={saving || isLoading || !enabled.length}
          onClick={() => update([])}
        >
          {t("reset")}
        </Button>
      </Section>
    </Section>
  );
}
