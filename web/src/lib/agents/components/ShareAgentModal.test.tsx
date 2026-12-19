import React, { useEffect } from "react";
import { render, screen, userEvent } from "@tests/setup/test-utils";
import {
  ShareAgentModal,
  type ShareAgentModalProps,
} from "@/lib/agents/components/ShareAgentModal";
import { useCreateModal } from "@opal/components";
import type { FullAgent } from "@/lib/agents/types";

let mockAgentOverride: Partial<FullAgent> = {};
let mockRefresh: () => Promise<void> = async () => {};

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
  useAgent: jest.fn(() => ({
    agent: {
      admin_count: 1,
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
      allow_delegation: false,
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

    expect(
      await screen.findByText("Anyone in your organization")
    ).toBeInTheDocument();
    expect(screen.queryByText("Only those invited")).not.toBeInTheDocument();
  });

  it("names Available for a group of a private agent that follows everyone", async () => {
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
    renderShareAgentModal();

    await userEvent.click(
      await screen.findByRole("button", { name: "Update access for Eng" })
    );
    expect(
      await screen.findByText("Same as everyone (Available)")
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Same as everyone (Required)")
    ).not.toBeInTheDocument();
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
});
