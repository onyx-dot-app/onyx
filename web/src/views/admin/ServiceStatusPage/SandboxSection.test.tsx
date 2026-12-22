import type { SandboxNodeStatus, SandboxStatus } from "@onyx-ai/shared/api";
import { render, screen } from "@tests/setup/test-utils";
import { useSandboxStatus } from "@/lib/sandbox-status/hooks";
import SandboxSection from "@/views/admin/ServiceStatusPage/SandboxSection";

jest.mock("@/lib/sandbox-status/hooks", () => ({
  useSandboxStatus: jest.fn(),
}));

const mockUseSandboxStatus = useSandboxStatus as jest.MockedFunction<
  typeof useSandboxStatus
>;

function mockStatus(
  status: SandboxStatus | undefined,
  error?: Error,
  readAt: number = Date.now()
): void {
  mockUseSandboxStatus.mockReturnValue({
    data: status && { status, readAt },
    error,
    isLoading: false,
    isValidating: false,
    mutate: jest.fn(),
  });
}

function status(overrides: Partial<SandboxStatus>): SandboxStatus {
  return {
    runtime: "auto",
    template: "craft-fc-abc1234",
    tools_offered: true,
    tools_off_reason: null,
    container_backend: false,
    new_sandbox_backend: "firecracker",
    firecracker_off_reason: null,
    nodes: [],
    ...overrides,
  };
}

function node(overrides: Partial<SandboxNodeStatus>): SandboxNodeStatus {
  return {
    node_id: "node-a",
    live: true,
    draining: false,
    has_template: true,
    last_report_age_seconds: 7,
    agent_version: "0.8.0",
    templates: ["craft-fc-abc1234-0123456789ab"],
    vm_count: 2,
    max_vms: 10,
    vm_slots_used: 2,
    ...overrides,
  };
}

describe("SandboxSection", () => {
  it("shows why tools are off when no node is registered", () => {
    mockStatus(
      status({
        tools_offered: false,
        tools_off_reason: "NO_REGISTERED_NODE",
        new_sandbox_backend: null,
        firecracker_off_reason: "NO_REGISTERED_NODE",
      })
    );
    render(<SandboxSection />);

    expect(screen.getByText("Tools Off")).toBeInTheDocument();
    expect(
      screen.getByText(/No sandbox node is registered\. Add KVM nodes/)
    ).toBeInTheDocument();
    expect(screen.getByText("auto")).toBeInTheDocument();
    expect(screen.getByText("None")).toBeInTheDocument();
    expect(
      screen.getByText("No sandbox node is registered.")
    ).toBeInTheDocument();
    expect(screen.queryAllByTestId("sandbox-status-node")).toHaveLength(0);
  });

  it("lists nodes with their template and report state", () => {
    mockStatus(
      status({
        nodes: [
          node({}),
          node({
            node_id: "node-b",
            live: false,
            has_template: false,
            last_report_age_seconds: null,
            agent_version: null,
            templates: [],
            vm_count: null,
            max_vms: null,
            vm_slots_used: null,
          }),
        ],
      })
    );
    render(<SandboxSection />);

    expect(screen.getByText("Tools Available")).toBeInTheDocument();
    expect(screen.getByText("Firecracker VMs")).toBeInTheDocument();
    expect(screen.getByText("of 2")).toBeInTheDocument();
    expect(screen.getAllByTestId("sandbox-status-node")).toHaveLength(2);
    expect(screen.getByText("7 seconds ago")).toBeInTheDocument();
    expect(screen.getByText("of 10")).toBeInTheDocument();
    expect(screen.getByText("Agent version: 0.8.0")).toBeInTheDocument();
    expect(screen.getAllByText("No report yet")).toHaveLength(2);
    expect(screen.getByText("Not Reporting")).toBeInTheDocument();
  });

  it("counts VMs only on live nodes and says when a count is missing", () => {
    mockStatus(
      status({
        nodes: [
          node({ vm_count: 3 }),
          node({ node_id: "node-b", live: false, vm_count: 5 }),
          node({ node_id: "node-c", vm_count: null, max_vms: null }),
        ],
      })
    );
    render(<SandboxSection />);

    // The stat's label, then its value and unit.
    expect(
      screen.getByText("VMs on Live Nodes").parentElement
    ).toHaveTextContent(/^VMs on Live Nodes3 1 node not reported$/);
  });

  it("says why containers serve when every Firecracker node drains", () => {
    mockStatus(
      status({
        container_backend: true,
        new_sandbox_backend: "container",
        nodes: [node({ draining: true })],
      })
    );
    render(<SandboxSection />);

    expect(screen.getByText("Containers")).toBeInTheDocument();
    expect(
      screen.getByText(/Every live sandbox node with the template is draining/)
    ).toBeInTheDocument();
  });

  it("counts the report age from the read, not from the response", () => {
    mockStatus(
      status({ nodes: [node({ last_report_age_seconds: 7 })] }),
      undefined,
      Date.now() - 120_000
    );
    render(<SandboxSection />);

    expect(screen.getByText("2 minutes ago")).toBeInTheDocument();
    expect(screen.queryByText("7 seconds ago")).not.toBeInTheDocument();
  });

  it("says firecracker offers tools without a node check", () => {
    mockStatus(status({ runtime: "firecracker" }));
    render(<SandboxSection />);

    expect(
      screen.getByText(/The runtime is firecracker, so chats always get/)
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/At least one sandbox node is live/)
    ).not.toBeInTheDocument();
  });

  it("says why containers serve when auto has no Firecracker node", () => {
    mockStatus(
      status({
        container_backend: true,
        new_sandbox_backend: "container",
        firecracker_off_reason: "NO_REGISTERED_NODE",
      })
    );
    render(<SandboxSection />);

    expect(screen.getByText("Tools Available")).toBeInTheDocument();
    expect(screen.getByText("Containers")).toBeInTheDocument();
    expect(
      screen.getByText("New sandboxes run as containers in the cluster.")
    ).toBeInTheDocument();
    expect(
      screen.getByText(/No sandbox node is registered\. Add KVM nodes/)
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/At least one sandbox node is live/)
    ).not.toBeInTheDocument();
  });

  it("leaves out the nodes when the runtime does not use them", () => {
    mockStatus(
      status({
        runtime: "pod",
        container_backend: true,
        new_sandbox_backend: "container",
        firecracker_off_reason: "RUNTIME_WITHOUT_FIRECRACKER",
      })
    );
    render(<SandboxSection />);

    expect(screen.getByText("Containers")).toBeInTheDocument();
    expect(screen.queryByText("Sandbox Nodes")).not.toBeInTheDocument();
    expect(screen.queryByText(/^Template:/)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/The sandbox runtime is not Firecracker/)
    ).not.toBeInTheDocument();
  });

  it("keeps the last status and warns when a refresh fails", () => {
    mockStatus(
      status({
        tools_offered: false,
        tools_off_reason: "NO_REGISTERED_NODE",
        new_sandbox_backend: null,
      }),
      new Error("network")
    );
    render(<SandboxSection />);

    expect(
      screen.getByText("Unable to refresh the sandbox status")
    ).toBeInTheDocument();
    expect(screen.getByText("Tools Off")).toBeInTheDocument();
  });

  it("shows the error when the first read fails", () => {
    mockStatus(undefined, new Error("network"));
    render(<SandboxSection />);

    expect(
      screen.getByText("Unable to load the sandbox status.")
    ).toBeInTheDocument();
    expect(screen.queryByText("Tools Off")).not.toBeInTheDocument();
  });
});
