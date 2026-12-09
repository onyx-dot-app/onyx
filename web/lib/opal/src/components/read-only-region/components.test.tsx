import { render, screen } from "@tests/setup/test-utils";
import {
  Button,
  InputDateRangePicker,
  InputSingleSelect,
  InputTypeIn,
  ReadOnlyRegion,
} from "@opal/components";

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
        <Button>Open the connector</Button>
        <InputTypeIn aria-label="Name" value="Docs" onChange={() => {}} />
        <InputTypeIn
          aria-label="Search"
          icon="search"
          value=""
          onChange={() => {}}
        />
      </div>
    );
  }

  test("turns off the input fields and keeps everything else", () => {
    render(
      <ReadOnlyRegion readable tooltip="Read-only">
        <Page />
      </ReadOnlyRegion>
    );

    expect(screen.getByRole("textbox", { name: "Name" })).toBeDisabled();
    expect(screen.getByRole("searchbox", { name: "Search" })).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "Open the connector" })
    ).toBeEnabled();
    expect(
      screen.getByText("Indexed 1,204 documents.").closest("[inert]")
    ).toBeNull();
    expect(screen.getByRole("link", { name: "Open the docs" })).toHaveAttribute(
      "href",
      "https://docs.onyx.app"
    );
    // The reason lives elsewhere; no tooltip over the page.
    expect(screen.queryByText("Read-only")).toBeNull();
  });

  test("readOnly false leaves the fields on", () => {
    render(
      <ReadOnlyRegion readable readOnly={false}>
        <Page />
      </ReadOnlyRegion>
    );

    expect(screen.getByRole("textbox", { name: "Name" })).toBeEnabled();
  });

  test("keeps fields that only find or filter what is shown", () => {
    render(
      <ReadOnlyRegion readable>
        <InputTypeIn
          aria-label="Find documents"
          readingAid
          value=""
          onChange={() => {}}
        />
        <InputDateRangePicker
          value={{ from: new Date(2026, 7, 1), to: new Date(2026, 7, 4) }}
          onValueChange={() => {}}
        />
        <InputSingleSelect
          readingAid
          aria-label="Feedback"
          placeholder="Any feedback"
          value="all"
          options={[{ value: "all", title: "Any feedback" }]}
        />
      </ReadOnlyRegion>
    );

    expect(
      screen.getByRole("textbox", { name: "Find documents" })
    ).toBeEnabled();
    expect(screen.getByRole("button", { name: /custom range/i })).toBeEnabled();
    expect(screen.getByRole("combobox", { name: "Feedback" })).toBeEnabled();
  });
});
