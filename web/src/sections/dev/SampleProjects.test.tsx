import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { SampleProjects } from "./SampleProjects";

it("deletes only empty projects that this browser seeded and the user left unchanged", async () => {
  const user = setupUser();
  const projects = ["Roadmap", "Research", "Launch", "Roadmap"].map(
    (label, id) => ({
      id,
      user_id: "owner",
      name: "[Dev] " + label,
      created_at: "today",
      chat_sessions: [],
    })
  );
  const list = "/api/user/projects";
  const fetchMock = mockFetch({
    [list]: projects,
    [list + "/0/details"]: { project: projects[0], files: [] },
    [list + "/1/details"]: { project: projects[1], files: [{ id: 1 }] },
    [list + "/2/details"]: {
      project: { ...projects[2], chat_sessions: [{ id: 2 }] },
      files: [],
    },
    ["DELETE " + list + "/0"]: null,
  });
  for (const project of projects.slice(0, 3))
    localStorage.setItem(`dev-project:owner:${project.id}:today`, project.name);
  try {
    render(<SampleProjects />);
    await user.click(
      await screen.findByRole("button", { name: "Clear empty demo projects" })
    );
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(list + "/2/details")
    );
    expect(
      fetchMock.mock.calls.filter(([, options]) => options?.method === "DELETE")
    ).toEqual([[list + "/0", { method: "DELETE" }]]);
    expect(localStorage.getItem("dev-project:owner:0:today")).toBeNull();
  } finally {
    fetchMock.mockRestore();
    localStorage.clear();
  }
});
