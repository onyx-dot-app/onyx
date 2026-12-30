"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { SvgChevronDown, SvgChevronUp, SvgDevKit } from "@opal/icons";
import { Section, toast } from "@opal/layouts";
import { useSearchParams } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useSeeds } from "@/lib/dev/hooks";
import { parseUsageTab } from "@/lib/usage/tabs";

const categories = new Map<string, string>([
  [ADMIN_ROUTES.USERS.path, "Users"],
  [ADMIN_ROUTES.GROUPS.path, "Groups"],
  [ADMIN_ROUTES.USAGE.path, "Usage"],
  [ADMIN_ROUTES.INDEXING_STATUS.path, "Index attempts"],
  [ADMIN_ROUTES.CONNECTORS.path, "Connectors"],
  [ADMIN_ROUTES.EXPORT_LOGS.path, "Audit log"],
]);

function adminDemoCategory(pathname: string, tab: string | null) {
  const path = pathname.replace(/^\/ee\//, "/");
  // One page shows the usage records and the analytics records, a tab for each.
  if (path === ADMIN_ROUTES.USAGE.path && parseUsageTab(tab) === "analytics")
    return "Analytics";
  return categories.get(path);
}

export function AdminSimulation({ pathname }: { pathname: string }) {
  const t = useTranslations("devMode");
  const { workspace, executeDemo } = useSeeds();
  const [open, setOpen] = useState(true);
  const [pending, setPending] = useState(false);
  const category = adminDemoCategory(pathname, useSearchParams().get("tab"));
  const rows = workspace?.records.filter(
    (row) => row.scope === "admin" && row.category === category
  );
  if (!category || !rows?.length) return null;
  const connectors = category === "Connectors";

  return (
    <Section
      height="fit"
      shrink={false}
      gap={2}
      padding={[2, 4]}
      alignItems="stretch"
      className="border-b border-border-01 bg-background-tint-01"
    >
      <Section
        height="fit"
        flexDirection="row"
        justifyContent="start"
        gap={2}
        wrap
      >
        <Button
          size="sm"
          icon={SvgDevKit}
          rightIcon={open ? SvgChevronUp : SvgChevronDown}
          prominence="secondary"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {t("simulation")}
        </Button>
        <Text font="main-content-emphasis">{category}</Text>
        <Text font="secondary-body" color="text-03">
          {String(rows.length)}
        </Text>
        {open && connectors && (
          <Text font="secondary-body" color="text-03">
            {t("connectorSync")}
          </Text>
        )}
      </Section>
      {open && (
        <Section
          height="fit"
          justifyContent="start"
          gap={1}
          className="max-h-[24dvh] overflow-y-auto overscroll-contain"
        >
          {rows.map((row) => (
            <Section
              key={row.id}
              height="fit"
              shrink={false}
              flexDirection="row"
              justifyContent="start"
              gap={2}
              padding={[2, 3]}
              wrap
              className="rounded-12 bg-background-tint-00"
            >
              <Text font="main-content-emphasis">{row.title}</Text>
              <Text font="secondary-body" color="text-03">
                {row.detail}
              </Text>
              {row.state && <Text font="secondary-body">{row.state}</Text>}
              {connectors &&
                executeDemo &&
                workspace?.profiles.admin !== "restricted" && (
                  <Button
                    size="sm"
                    prominence="secondary"
                    disabled={pending}
                    onClick={async () => {
                      setPending(true);
                      try {
                        await executeDemo({ id: row.id, action: "sync" });
                      } catch {
                        toast.error(t("actions.retry"));
                      } finally {
                        setPending(false);
                      }
                    }}
                  >
                    {t("actions.sync")}
                  </Button>
                )}
            </Section>
          ))}
        </Section>
      )}
    </Section>
  );
}
