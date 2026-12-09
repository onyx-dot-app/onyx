import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import { ReadOnlyRegion, Tabs } from "@opal/components";

function Content() {
  return (
    <div>
      <button type="button">Save</button>
      <div role="button" tabIndex={0} data-testid="card">
        A card with a key handler
      </div>
    </div>
  );
}

test("a read-only region disables form controls and is inert", () => {
  render(
    <ReadOnlyRegion tooltip="Available on the Enterprise plan">
      <Content />
    </ReadOnlyRegion>
  );

  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  // The disabled fieldset does not reach a focusable div; inert does.
  expect(screen.getByTestId("card").closest("[inert]")).not.toBeNull();
});

test("the reason stays outside the inert part, so it is still announced", () => {
  render(
    <ReadOnlyRegion tooltip="Available on the Enterprise plan">
      <Content />
    </ReadOnlyRegion>
  );

  const reason = screen.getByText("Available on the Enterprise plan");
  expect(reason).toBeInTheDocument();
  expect(reason.closest("[inert]")).toBeNull();
});

test("readOnly false renders the children as they are", () => {
  render(
    <ReadOnlyRegion readOnly={false}>
      <Content />
    </ReadOnlyRegion>
  );

  expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  expect(screen.getByTestId("card").closest("[inert]")).toBeNull();
});

describe("readable", () => {
  function Page() {
    return (
      <div>
        <p>Indexed 1,204 documents.</p>
        <a href="https://docs.onyx.app">Open the docs</a>
        <button type="button">Save</button>
        <input aria-label="Name" />
      </div>
    );
  }

  test("disables the form controls but keeps the content usable", () => {
    render(
      <ReadOnlyRegion readable tooltip="Read-only">
        <Page />
      </ReadOnlyRegion>
    );

    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getByRole("textbox", { name: "Name" })).toBeDisabled();
    // Not inert, not dimmed as a whole: text and links stay usable.
    expect(
      screen.getByText("Indexed 1,204 documents.").closest("[inert]")
    ).toBeNull();
    expect(
      screen
        .getByText("Indexed 1,204 documents.")
        .closest("[data-opal-disabled]")
    ).toBeNull();
    expect(screen.getByRole("link", { name: "Open the docs" })).toHaveAttribute(
      "href",
      "https://docs.onyx.app"
    );
    // The reason lives elsewhere; no tooltip over the page.
    expect(screen.queryByText("Read-only")).toBeNull();
  });

  test("readOnly false leaves the controls enabled", () => {
    render(
      <ReadOnlyRegion readable readOnly={false}>
        <Page />
      </ReadOnlyRegion>
    );

    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  test("tabs keep working, so every tab can be read", async () => {
    render(
      <ReadOnlyRegion readable>
        <Tabs defaultValue="setup">
          <Tabs.List>
            <Tabs.Trigger value="setup">Setup</Tabs.Trigger>
            <Tabs.Trigger value="runs">Runs</Tabs.Trigger>
          </Tabs.List>
          <Tabs.Content value="setup">Setup details</Tabs.Content>
          <Tabs.Content value="runs">Run history</Tabs.Content>
        </Tabs>
      </ReadOnlyRegion>
    );

    // Radix selects a tab on mouse down.
    await act(async () => {
      fireEvent.mouseDown(screen.getByRole("tab", { name: "Runs" }), {
        button: 0,
      });
    });

    expect(screen.getByRole("tabpanel")).toHaveTextContent("Run history");
  });
});
