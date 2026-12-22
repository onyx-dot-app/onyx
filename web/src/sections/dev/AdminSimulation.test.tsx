import type { DemoRecord, WorkspaceSeedState } from "@onyx-ai/shared/api";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import { SeedContext } from "@/lib/dev/hooks";
import { AdminSimulation } from "./AdminSimulation";

const routes = [
  ["/admin/users", "Users"],
  ["/ee/admin/groups", "Groups"],
  ["/admin/performance/analytics", "Analytics"],
  ["/ee/admin/performance/usage", "Usage"],
  ["/admin/indexing-status", "Index attempts"],
  ["/admin/connectors", "Connectors"],
  ["/ee/admin/export-logs", "Audit log"],
] as const;

const records: DemoRecord[] = routes.map(([id, category]) => ({
  id,
  category,
  scope: "admin",
  title: `Example ${category}`,
  detail: "Seeded record",
  state: category === "Connectors" ? "Indexed" : "",
}));
const workspace: WorkspaceSeedState = {
  profiles: { admin: "populated" },
  ids: {},
  revision: null,
  run_chats: {},
  mock_chats: [],
  records: [
    ...records,
    {
      id: "other",
      category: "Users",
      scope: "chats",
      title: "Other scope",
      detail: "",
      state: "",
    },
  ],
  gallery: { ids: [], total: 0, kept: 0 },
  runs: [],
};

function show(pathname: string) {
  const executeDemo = jest.fn().mockResolvedValue(undefined);
  render(
    <SeedContext.Provider value={{ workspace, executeDemo }}>
      <AdminSimulation pathname={pathname} />
    </SeedContext.Provider>
  );
  return executeDemo;
}

it.each(routes)(
  "shows only the relevant simulated data on %s",
  (pathname, category) => {
    show(pathname);
    expect(screen.getByText(`Example ${category}`)).toBeVisible();
    expect(screen.getAllByText("Seeded record")).toHaveLength(1);
    expect(screen.queryByText("Other scope")).not.toBeInTheDocument();
    if (category !== "Connectors")
      expect(
        screen.queryByRole("button", { name: "Sync" })
      ).not.toBeInTheDocument();
  }
);

it("does not render outside the demo pages or without seeds", () => {
  render(<AdminSimulation pathname="/admin/users" />);
  show("/admin/connectors/github/edit/22");
  expect(screen.queryByText("Simulation")).not.toBeInTheDocument();
});

it("sends only a local connector command and can collapse the panel", async () => {
  const user = setupUser();
  const executeDemo = show("/admin/connectors");
  await user.click(screen.getByRole("button", { name: "Sync" }));
  expect(executeDemo).toHaveBeenCalledTimes(1);
  expect(executeDemo).toHaveBeenCalledWith({
    id: "/admin/connectors",
    action: "sync",
  });
  await user.click(screen.getByRole("button", { name: "Simulation" }));
  expect(screen.queryByText("Indexed")).not.toBeInTheDocument();
});
