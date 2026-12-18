import { CUSTOMIZE_TABS, customizeTabHref } from "@/lib/customize/paths";
import { startTransition } from "react";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useTranslations } from "next-intl";
import {
  useNavigation,
  useUrlPathname,
  useSearchParams,
} from "@opal/navigation";
import { Button } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgPlus, SvgTrash } from "@opal/icons";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import type { Collection, useExamples } from "@/lib/dev/hooks";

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
  enabled,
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
  if (!relevant.length) return null;
  function update(next: Collection[]) {
    const target =
      path.split("/").find(isFixtureId) ??
      params.get(SEARCH_PARAM_NAMES.CHAT_ID) ??
      params.get(SEARCH_PARAM_NAMES.PROJECT_ID) ??
      params.get(SEARCH_PARAM_NAMES.AGENT_ID) ??
      "";
    const leavingDetail = enabled.some(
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
      if (leavingDetail) navigation.go(listAfterClear(path), { replace: true });
      setEnabled(next);
    });
  }
  return (
    <Section
      height="fit"
      gap={2}
      padding={[3, 0, 0, 0]}
      className="border-t border-border-01"
    >
      {relevant.map((key) => {
        const active = enabled.includes(key);
        return (
          <Button
            key={key}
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
              count: data[key].length,
            })}
          </Button>
        );
      })}
      <Section height="fit" flexDirection="row" gap={2}>
        <Button
          size="sm"
          prominence="tertiary"
          disabled={enabled.length === collections.length}
          onClick={() => update(collections)}
        >
          {t("all")}
        </Button>
        <Button
          size="sm"
          prominence="tertiary"
          disabled={!enabled.length}
          onClick={() => update([])}
        >
          {t("reset")}
        </Button>
      </Section>
    </Section>
  );
}
