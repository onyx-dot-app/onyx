import React, { useEffect } from "react";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import {
  ShareAgentModal,
  type ShareAgentModalProps,
} from "@/lib/agents/components/ShareAgentModal";
import { useCreateModal } from "@opal/components";
import type { FullAgent } from "@/lib/agents/types";

let mockAgentOverride: Partial<FullAgent> = {};
let mockRefresh: () => Promise<void> = async () => {};
const mockSetAgentInstallationPolicy = jest.fn(async () => undefined);

jest.mock("@/lib/agents/svc", () => ({
  ...jest.requireActual("@/lib/agents/svc"),
  setAgentInstallationPolicy: (...args: unknown[]) =>
    mockSetAgentInstallationPolicy(...(args as [])),
}));

jest.mock("@/hooks/useShareableUsers", () => ({
  __esModule: true,
  default: jest.fn(() => ({
    data: [
      {
        email: "owner@example.com",
        id: "owner-id",
      },
    ],
  })),
}));

jest.mock("@/hooks/useShareableGroups", () => ({
  __esModule: true,
  default: jest.fn(() => ({ data: [] })),
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: jest.fn(() => ({
    isAdmin: false,
    user: { id: "owner-id", email: "owner@example.com" },
    adminCapabilities: [],
  })),
}));

jest.mock("@/lib/agents/hooks", () => ({
  useAgent: jest.fn((agentId: number | null) => ({
    agent:
      agentId === null
        ? null
        : {
            admin_count: 1,
            allow_delegation: false,
            attached_document_count: 0,
            builtin_persona: false,
            datetime_aware: false,
            default_model_configuration_id: null,
            description: "Test agent",
            display_priority: null,
            document_sets: [],
            group_shares: [],
            groups: [],
            hierarchy_node_count: 0,
            id: 101,
            installation_policy: "AVAILABLE",
            is_listed: true,
            is_public: false,
            labels: [],
            name: "Demo Agent",
            owner: {
              email: "owner@example.com",
              id: "owner-id",
            },
            owner_group: null,
            ownership_vacant: false,
            public_permission: "VIEWER",
            replace_base_system_prompt: false,
            search_start_date: null,
            sharing_status: "PRIVATE",
            starter_messages: null,
            system_prompt: null,
            task_prompt: null,
            tool_ids: [],
            tools: [],
            uploaded_image_id: undefined,
            user_file_ids: [],
            user_permission: "OWNER",
            user_shares: [],
            users: [],
            ...mockAgentOverride,
          },
    refresh: jest.fn(() => mockRefresh()),
  })),
  useLabels: jest.fn(() => ({
    createLabel: jest.fn(),
    labels: [],
  })),
}));

function ModalHarness(props: ShareAgentModalProps) {
  const modal = useCreateModal();

  useEffect(() => {
    modal.toggle(true);
  }, [modal]);

  return (
    <modal.Provider>
      <ShareAgentModal {...props} />
    </modal.Provider>
  );
}

function renderShareAgentModal(overrides: Partial<ShareAgentModalProps> = {}) {
  const props: ShareAgentModalProps = {
    agentId: 101,
    groupIds: [],
    isPublic: false,
    labelIds: [],
    userIds: [],
    ...overrides,
  };

  return render(<ModalHarness {...props} />);
}

describe("ShareAgentModal", () => {
  beforeEach(() => {
    mockAgentOverride = {};
    mockRefresh = async () => {};
  });

  it("hydrates from the refetched agent, not the cached one", async () => {
    mockRefresh = async () => {
      mockAgentOverride = { is_public: true, sharing_status: "PUBLIC" };
    };

    renderShareAgentModal();

    await waitFor(() =>
      expect(
        screen.getByRole("radio", { name: "Anyone in your organization" })
      ).toHaveAttribute("aria-checked", "true")
    );
    expect(
      screen.getByRole("radio", { name: "Only those invited" })
    ).toHaveAttribute("aria-checked", "false");
    // The organization's level shows once the organization has access.
    expect(
      screen.getByRole("combobox", { name: "Everyone in the organization" })
    ).toBeInTheDocument();
  });

  it("renders the new share view", async () => {
    renderShareAgentModal();

    expect(await screen.findByText(/Share/)).toBeInTheDocument();
    expect(
      await screen.findByPlaceholderText("Add users, groups, and accounts")
    ).toBeInTheDocument();
    expect(screen.getByText("Admins")).toBeInTheDocument();
    expect(screen.getByText("Only those invited")).toBeInTheDocument();
  });

  it("keeps the add field valid and group rows read-only without group sharing", async () => {
    // An editor, not the owner, without MANAGE_AGENTS: the server refuses
    // any group share change and the picker offers no groups.
    mockAgentOverride = {
      group_shares: [
        { group_id: 7, group_name: "Sales", permission: "VIEWER" },
      ],
      owner: { id: "someone-else", email: "someone@example.com" },
      user_permission: "EDITOR",
    };

    renderShareAgentModal();

    expect(await screen.findByText("Sales")).toBeInTheDocument();
    expect(
      screen.getByRole("combobox", { name: "Add users, groups, and accounts" })
    ).not.toHaveAttribute("aria-invalid", "true");
    expect(
      screen.queryByRole("button", { name: "Update access for Sales" })
    ).not.toBeInTheDocument();
  });

  it("shows the organization access level only when the organization has access", async () => {
    renderShareAgentModal();

    expect(
      await screen.findByRole("radio", { name: "Only those invited" })
    ).toHaveAttribute("aria-checked", "true");
    expect(
      screen.queryByRole("combobox", { name: "Everyone in the organization" })
    ).not.toBeInTheDocument();
  });

  it("shows the creator as the owner of a new agent", async () => {
    renderShareAgentModal({ agentId: undefined });

    expect(
      await screen.findByText("owner@example.com (you)")
    ).toBeInTheDocument();
  });

  it("lets the owner change a kept group's level but not remove it without group sharing", async () => {
    mockAgentOverride = {
      group_shares: [
        { group_id: 7, group_name: "Sales", permission: "VIEWER" },
      ],
    };
    const user = setupUser();
    renderShareAgentModal();

    await user.click(
      await screen.findByRole("button", { name: "Update access for Sales" })
    );
    expect(
      screen.getByRole("option", { name: /Can edit/ })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("menuitem", { name: "Remove Access" })
    ).not.toBeInTheDocument();
  });

  it("sets a group's availability in the group's menu, as Available while the agent is private", async () => {
    mockAgentOverride = {
      installation_policy: "REQUIRED",
      group_shares: [
        {
          group_id: 7,
          group_name: "Eng",
          permission: "VIEWER",
          installation_policy: null,
        },
      ],
      permissions: { set_policy: true },
    };
    const user = setupUser();
    renderShareAgentModal();

    await user.click(
      await screen.findByRole("button", { name: "Update access for Eng" })
    );
    expect(
      await screen.findByText("Same as everyone (Available)")
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Same as everyone (Required)")
    ).not.toBeInTheDocument();
  });

  it("saves the organization availability of a public agent", async () => {
    mockAgentOverride = {
      is_public: true,
      sharing_status: "PUBLIC",
      installation_policy: "AVAILABLE",
      permissions: { set_policy: true },
    };
    const user = setupUser();
    renderShareAgentModal();

    await user.click(
      await screen.findByRole("combobox", { name: "Availability" })
    );
    await user.click(await screen.findByRole("option", { name: /Required/ }));
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(mockSetAgentInstallationPolicy).toHaveBeenCalledWith(101, {
        installation_policy: "REQUIRED",
        group_settings: [],
      })
    );
  });

  it("shows no availability for a private agent", async () => {
    mockAgentOverride = { permissions: { set_policy: true } };
    renderShareAgentModal();

    expect(
      await screen.findByRole("radio", { name: "Only those invited" })
    ).toHaveAttribute("aria-checked", "true");
    expect(
      screen.queryByRole("combobox", { name: "Availability" })
    ).not.toBeInTheDocument();
  });
});
