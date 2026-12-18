"use client";

import { createContext, useEffect, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import { Button, Tabs, Text } from "@opal/components";
import { SvgTerminal, SvgDevKit, SvgX } from "@opal/icons";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useUrlPathname, useSearchParams } from "@opal/navigation";
import { SeedContext, useExamples } from "@/lib/dev/hooks";
import { hasPermission } from "@/lib/permissions/utils";
import { Permission } from "@/lib/types";
import { customizeTabHref } from "@/lib/customize/paths";
import { LocalIntegrations } from "./LocalIntegrations";
import { useWorkspace } from "@/lib/dev/workspace";
import WorkspaceControls from "./WorkspaceControls";
import { SeedControls } from "./Seeds";
import { UserContext, useUser } from "@/providers/UserProvider";

export const ChatToolsSlot = createContext<HTMLDivElement | null>(null);

const views = ["actual", "basic", "curator", "admin"] as const;
type View = (typeof views)[number];

// Mirrors the expanded SCOPED_MANAGER_PERMISSIONS in auth/permissions.py.
// These unlock navigation, but never count as global grants.
const scoped = [
  Permission.MANAGE_CONNECTORS,
  Permission.MANAGE_DOCUMENT_SETS,
  Permission.MANAGE_AGENTS,
  Permission.ADD_AGENTS,
  Permission.MANAGE_USER_GROUPS,
  Permission.MANAGE_ACTIONS,
  Permission.MANAGE_PLUGINS,
  Permission.READ_CONNECTORS,
  Permission.READ_DOCUMENT_SETS,
  Permission.READ_AGENTS,
  Permission.READ_AGENT_ANALYTICS,
  Permission.READ_USERS,
  Permission.READ_USER_GROUPS,
  Permission.CREATE_INTEGRATIONS,
  Permission.CREATE_PLUGINS,
];

export function previewPermissions(view: Exclude<View, "actual">) {
  const isAdmin = view === "admin";
  const permissions = isAdmin
    ? Object.values(Permission)
    : [Permission.BASIC_ACCESS];
  const adminCapabilities =
    view === "curator" ? [...permissions, ...scoped] : permissions;
  return { isAdmin, permissions, adminCapabilities };
}

function previewUser(actual: ReturnType<typeof useUser>, view: View) {
  if (!actual.user || view === "actual") return actual;
  const { isAdmin, permissions, adminCapabilities } = previewPermissions(view);
  return {
    ...actual,
    isAdmin,
    permissions,
    adminCapabilities,
    hasAdminAccess: view !== "basic",
    isCloudSuperuser: false,
    user: {
      ...actual.user,
      is_admin: isAdmin,
      is_superuser: false,
      is_cloud_superuser: false,
      is_group_manager: view === "curator",
      effective_permissions: permissions,
      admin_capabilities: adminCapabilities,
    },
  };
}

export function DevMode({ children }: { children: ReactNode }) {
  const actual = useUser();
  const path = useUrlPathname();
  const params = useSearchParams();
  const showReplay =
    path === "/app" &&
    !params.has(SEARCH_PARAM_NAMES.SHARED_CHAT_ID) &&
    !params.has(SEARCH_PARAM_NAMES.SUBAGENT_ID);
  const t = useTranslations("devMode");
  const [open, setOpen] = useState(false);
  const [slot, setSlot] = useState<HTMLDivElement | null>(null);
  const [preview, setPreview] = useState<{ id: string; view: View }>();
  const id = actual.user?.id;
  const view = preview && preview.id === id ? preview.view : "actual";
  const context = previewUser(actual, view);
  const workspace = useWorkspace(id);
  const examples = useExamples(
    id,
    hasPermission(context.permissions, Permission.MANAGE_PLUGINS),
    workspace.data,
    workspace.data ? workspace.change : undefined
  );
  useEffect(() => {
    function toggle(event: KeyboardEvent) {
      if (
        event.altKey &&
        event.shiftKey &&
        event.code === "KeyD" &&
        !event.repeat
      ) {
        event.preventDefault();
        setOpen((value) => !value);
      }
    }
    window.addEventListener("keydown", toggle);
    return () => window.removeEventListener("keydown", toggle);
  }, []);

  return (
    <UserContext.Provider value={context}>
      <SeedContext.Provider value={examples.rows}>
        <ChatToolsSlot.Provider value={slot}>{children}</ChatToolsSlot.Provider>
      </SeedContext.Provider>
      {id && (
        <Section
          height="fit"
          width="fit"
          alignItems="end"
          gap={2}
          className="fixed bottom-4 end-4 z-50"
        >
          {open && (
            <Section
              height="fit"
              alignItems="stretch"
              width={24}
              padding={4}
              justifyContent="start"
              gap={4}
              className="max-h-[calc(100dvh-6rem)] max-w-[calc(100vw-2rem)] overflow-y-auto overscroll-contain rounded-16 border border-border-02 bg-linear-to-b from-theme-blue-01 to-background-tint-00 to-30% shadow-xl"
            >
              <Section
                height="fit"
                flexDirection="row"
                gap={3}
                justifyContent="start"
              >
                <Section
                  width="fit"
                  height="fit"
                  padding={2}
                  shrink={false}
                  className="rounded-12 bg-theme-blue-01 border border-border-01"
                >
                  <SvgDevKit className="size-5 stroke-theme-blue-05" />
                </Section>
                <Section
                  height="fit"
                  alignItems="start"
                  gap={0}
                  className="min-w-0 flex-1"
                >
                  <Text as="h2" font="heading-section" color="text-05">
                    {t("title")}
                  </Text>
                  <Text
                    as="p"
                    font="secondary-mono"
                    color="text-03"
                    maxLines={1}
                    overflowTooltip
                  >
                    {path}
                  </Text>
                </Section>
                <Button
                  size="md"
                  prominence="tertiary"
                  icon={SvgX}
                  aria-label={t("close")}
                  onClick={() => setOpen(false)}
                />
              </Section>
              <Section height="fit" alignItems="stretch" gap={2}>
                <Tabs
                  variant="contained"
                  value={view}
                  onValueChange={(value) => {
                    const option = views.find((item) => item === value);
                    if (option) setPreview({ id, view: option });
                  }}
                >
                  <Tabs.List>
                    {views.map((option) => (
                      <Tabs.Trigger key={option} value={option}>
                        {t(option)}
                      </Tabs.Trigger>
                    ))}
                  </Tabs.List>
                </Tabs>
                {view !== "actual" && (
                  <Text
                    as="p"
                    font="secondary-body"
                    color="text-03"
                    wordWrap="wrap-anywhere"
                  >
                    {t("notice", { email: actual.user?.email ?? "" })}
                  </Text>
                )}
              </Section>
              {showReplay && <div ref={setSlot} className="empty:hidden" />}
              {path === customizeTabHref("integrations") && (
                <LocalIntegrations
                  onRegistered={() =>
                    examples.setEnabled((rows) =>
                      rows.filter((row) => row !== "integrations")
                    )
                  }
                />
              )}
              {workspace.data ? (
                <WorkspaceControls
                  state={workspace.data}
                  change={workspace.change}
                  saving={workspace.saving}
                />
              ) : (
                !workspace.isLoading && <SeedControls {...examples} />
              )}
            </Section>
          )}
          <Button
            icon={SvgTerminal}
            variant={view === "actual" ? "default" : "action"}
            size="lg"
            tooltip={t("title") + " · Alt ⇧ D"}
            aria-label={t("title")}
            aria-expanded={open}
            onClick={() => setOpen(!open)}
          >
            {view === "actual" ? undefined : t(view)}
          </Button>
        </Section>
      )}
    </UserContext.Provider>
  );
}
