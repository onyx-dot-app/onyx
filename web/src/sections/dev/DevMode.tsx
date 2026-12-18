"use client";

import { chatModeAt } from "@/lib/dev/chatPolicy";
import { createContext, useEffect, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { ContentAction, Section, toast } from "@opal/layouts";
import {
  Button,
  Dropdown,
  Keycap,
  LineItemButton,
  Popover,
  Text,
} from "@opal/components";
import {
  SvgTerminal,
  SvgMessageCircle,
  SvgChevronDown,
  SvgUser,
  SvgX,
} from "@opal/icons";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { SeedContext, useExamples } from "@/lib/dev/hooks";
import { hasPermission } from "@/lib/permissions/utils";
import { Permission } from "@/lib/types";
import { customizeTabHref } from "@/lib/customize/paths";
import { LocalIntegrations } from "./LocalIntegrations";
import useChatSessions from "@/hooks/useChatSessions";
import { useWorkspace } from "@/lib/dev/workspace";
import WorkspaceControls from "./WorkspaceControls";
import { UserContext, useUser } from "@/providers/UserProvider";
import { ChatAlignmentGuides } from "@/sections/dev/ChatAlignmentGuides";
import "./dev-mode.css";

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
  const path = usePathname();
  const params = useSearchParams();
  const showReplay =
    path === "/app" &&
    !params.has(SEARCH_PARAM_NAMES.SHARED_CHAT_ID) &&
    !params.has(SEARCH_PARAM_NAMES.SUBAGENT_ID);
  const t = useTranslations("devMode");
  const [open, setOpen] = useState(false);
  const [panel, setPanel] = useState<HTMLDivElement | null>(null);
  const [slot, setSlot] = useState<HTMLDivElement | null>(null);
  const [preview, setPreview] = useState<{ id: string; view: View }>();
  const id = actual.user?.id;
  const view = preview && preview.id === id ? preview.view : "actual";
  const context = previewUser(actual, view);
  const workspace = useWorkspace(id);
  const { refreshChatSessions } = useChatSessions();
  const navigation = useNavigation();
  const mode = showReplay ? chatModeAt(params) : null;
  const mock = mode === "mock";
  async function newMockChat() {
    try {
      await workspace.change({ id: "chat", action: "create" }, (next) => {
        const created = next.mock_chats[0];
        if (created)
          navigation.go(`/app?${SEARCH_PARAM_NAMES.CHAT_ID}=${created}`);
      });
      await refreshChatSessions();
    } catch {
      toast.error(t("seedFailed"));
    }
  }
  const examples = useExamples({
    id,
    canManagePlugins: hasPermission(
      context.permissions,
      Permission.MANAGE_PLUGINS
    ),
    workspace: workspace.data,
    executeDemo: workspace.data ? workspace.change : undefined,
    workspaceLoading: workspace.isLoading,
    workspaceFailed: workspace.failed,
  });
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
      <SeedContext.Provider value={examples}>
        <ChatToolsSlot.Provider value={slot}>{children}</ChatToolsSlot.Provider>
      </SeedContext.Provider>
      {id && showReplay && <ChatAlignmentGuides slot={slot} panel={panel} />}
      {id && (
        <Popover open={open} onOpenChange={setOpen}>
          <Section
            width="fit"
            height="fit"
            className="fixed bottom-4 end-4 z-50"
          >
            <Popover.Trigger asChild>
              <Button
                icon={SvgTerminal}
                variant={!mock && view === "actual" ? "default" : "action"}
                size="lg"
                tooltip={t("title") + " · Alt ⇧ D"}
                aria-label={t("title")}
              >
                {mock ? t("mock") : view === "actual" ? undefined : t(view)}
              </Button>
            </Popover.Trigger>
          </Section>
          <Popover.Content
            ref={setPanel}
            data-dev-mode-panel
            side="top"
            align="end"
            sideOffset={8}
            width={80}
            padding={1}
            aria-label={t("title")}
            onInteractOutside={(event) => event.preventDefault()}
          >
            <Section
              height="fit"
              alignItems="stretch"
              justifyContent="start"
              gap={0}
              className="min-h-0 overflow-y-auto overscroll-contain"
            >
              <ContentAction
                title={t("title")}
                badge={
                  mock
                    ? { title: t("mock"), color: "info" }
                    : mode === "live"
                      ? { title: t("liveModel"), color: "warning" }
                      : undefined
                }
                font="main-content-emphasis"
                rightChildren={
                  <Section height="fit" width="fit" flexDirection="row" gap={1}>
                    {["Alt", "⇧", "D"].map((key) => (
                      <Keycap key={key}>{key}</Keycap>
                    ))}
                    <Popover.Close asChild>
                      <Button
                        size="md"
                        prominence="tertiary"
                        icon={SvgX}
                        aria-label={t("close")}
                      />
                    </Popover.Close>
                  </Section>
                }
              />
              <ContentAction
                icon={SvgUser}
                title={t("viewAs")}
                font="main-ui-body"
                rightChildren={
                  <Dropdown>
                    <Dropdown.Trigger asChild>
                      <Button
                        prominence="tertiary"
                        size="md"
                        rightIcon={SvgChevronDown}
                      >
                        {t(view)}
                      </Button>
                    </Dropdown.Trigger>
                    <Dropdown.Data
                      label={t("viewAs")}
                      value={view}
                      items={views.map((value) => ({
                        kind: "option",
                        value,
                        title: t(value),
                      }))}
                      onSelect={({ value }) => {
                        const option = views.find((item) => item === value);
                        if (option) setPreview({ id, view: option });
                      }}
                    />
                  </Dropdown>
                }
              />
              {view !== "actual" && (
                <Section height="fit" padding={[0, 2, 2, 2]} alignItems="start">
                  <Text
                    as="p"
                    font="secondary-body"
                    color="text-03"
                    wordWrap="wrap-anywhere"
                  >
                    {t("notice", { email: actual.user?.email ?? "" })}
                  </Text>
                </Section>
              )}
              {mode === "live" && (
                <Section height="fit" padding={2} alignItems="start">
                  <Text
                    as="p"
                    font="secondary-body"
                    color="text-03"
                    wordWrap="wrap-anywhere"
                  >
                    {t("live")}
                  </Text>
                </Section>
              )}
              {showReplay && workspace.data && (
                <LineItemButton
                  icon={SvgMessageCircle}
                  font="main-ui-body"
                  title={t("newMockChat")}
                  description={t("safe")}
                  disabled={workspace.saving}
                  onClick={newMockChat}
                />
              )}
              {showReplay && <div ref={setSlot} className="empty:hidden" />}
              {path === customizeTabHref("integrations") && (
                <LocalIntegrations />
              )}
              {workspace.failed && (
                <Section height="fit" gap={1} padding={2}>
                  <Text font="secondary-body" color="text-03">
                    {t("workspaceFailed")}
                  </Text>
                  <Button
                    size="sm"
                    prominence="secondary"
                    disabled={workspace.isValidating}
                    onClick={() =>
                      void workspace.retry().catch(() => undefined)
                    }
                  >
                    {t("actions.retry")}
                  </Button>
                </Section>
              )}
              {workspace.data && (
                <WorkspaceControls
                  state={workspace.data}
                  reseedMarketplaces={examples.marketplaceDemo?.reseed}
                  change={workspace.change}
                  saving={workspace.saving}
                />
              )}
            </Section>
          </Popover.Content>
        </Popover>
      )}
    </UserContext.Provider>
  );
}
