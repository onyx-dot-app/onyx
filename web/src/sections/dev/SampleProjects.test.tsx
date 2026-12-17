import { render, screen, setupUser } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import {
  SampleProjects,
  SampleProjectsProvider,
  SampleProjectRows,
} from "./SampleProjects";

it("keeps a single local batch across panel toggles without storage or API access", async () => {
  const user = setupUser();
  const fetchMock = mockFetch({});
  const storage = jest
    .spyOn(Storage.prototype, "getItem")
    .mockImplementation(() => {
      throw new Error("blocked");
    });
  const panel = (open: boolean) => (
    <SampleProjectsProvider>
      {open && <SampleProjects />}
      <SampleProjectRows />
    </SampleProjectsProvider>
  );
  try {
    const view = render(panel(true));
    await user.click(
      screen.getByRole("button", { name: "Seed 3 local demo projects" })
    );
    view.rerender(panel(false));
    expect(screen.getAllByText(/^\[Dev\]/)).toHaveLength(3);
    view.rerender(panel(true));
    await user.click(
      screen.getByRole("button", { name: "Clear local demo projects" })
    );
    expect(screen.queryByText(/^\[Dev\]/)).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  } finally {
    storage.mockRestore();
    fetchMock.mockRestore();
  }
});
