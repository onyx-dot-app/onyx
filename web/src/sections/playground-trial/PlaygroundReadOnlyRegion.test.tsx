import { render, screen } from "@tests/setup/test-utils";
import { InputTypeIn } from "@opal/components";
import PlaygroundReadOnlyRegion from "@/sections/playground-trial/PlaygroundReadOnlyRegion";

let mockSettings: Record<string, unknown> = {};
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings,
}));

function Page() {
  return (
    <div>
      <p>3 connectors indexed.</p>
      <InputTypeIn aria-label="Name" value="Docs" onChange={() => {}} />
    </div>
  );
}

beforeEach(() => {
  mockSettings = { is_playground: true, application_status: "read_only" };
});

describe("a page in the read-only week", () => {
  test("keeps its text and turns its input fields off", () => {
    render(
      <PlaygroundReadOnlyRegion>
        <Page />
      </PlaygroundReadOnlyRegion>
    );

    expect(screen.getByText("3 connectors indexed.")).toBeVisible();
    expect(screen.getByRole("textbox", { name: "Name" })).toBeDisabled();
  });

  test("a chat is exempt: its composer locks itself", () => {
    render(
      <PlaygroundReadOnlyRegion exempt>
        <Page />
      </PlaygroundReadOnlyRegion>
    );

    expect(screen.getByRole("textbox", { name: "Name" })).toBeEnabled();
  });

  test.each([
    { is_playground: true, application_status: "active" },
    { is_playground: false, application_status: "read_only" },
  ])("is open otherwise (%o)", (settings) => {
    mockSettings = settings;
    render(
      <PlaygroundReadOnlyRegion>
        <Page />
      </PlaygroundReadOnlyRegion>
    );

    expect(screen.getByRole("textbox", { name: "Name" })).toBeEnabled();
  });
});
