import React from "react";
import { render, screen, act, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import { Formik, useFormikContext } from "formik";
import { AgentDraftManager } from "@/sections/agents/editor/AgentFields";
import { draftKey } from "@/hooks/useDraft";

const KEY = draftKey("agent-editor", "new");

function FormReadout() {
  const { values, setFieldValue } = useFormikContext<{
    name: string;
    integrations?: { argument_overrides?: unknown[] }[];
  }>();
  return (
    <>
      <div data-testid="name">{values.name}</div>
      <div data-testid="integrations">
        {values.integrations?.length ?? "missing"}
      </div>
      <div data-testid="overrides">
        {values.integrations
          ?.map((integration) =>
            Array.isArray(integration.argument_overrides)
              ? integration.argument_overrides.length
              : "missing"
          )
          .join(",")}
      </div>
      <button onClick={() => setFieldValue("name", "edited")}>edit</button>
    </>
  );
}

function renderManager() {
  const clearRef = React.createRef<(() => void) | null>();
  const utils = render(
    <Formik
      initialValues={{ name: "", integrations: [] }}
      onSubmit={() => {}}
      validateOnChange={false}
      validateOnBlur={false}
      validateOnMount={false}
    >
      <>
        <AgentDraftManager storageKey={KEY} clearRef={clearRef} />
        <FormReadout />
      </>
    </Formik>
  );
  return { ...utils, clearRef };
}

describe("AgentDraftManager", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    sessionStorage.clear();
  });

  afterEach(() => {
    act(() => {
      jest.runOnlyPendingTimers();
    });
    jest.useRealTimers();
  });

  it("auto-restores a stored draft into the form on mount", () => {
    sessionStorage.setItem(KEY, JSON.stringify({ name: "draft name" }));
    renderManager();
    expect(screen.getByTestId("name")).toHaveTextContent("draft name");
  });

  it("keeps the form's value of a field that an older draft lacks", () => {
    sessionStorage.setItem(KEY, JSON.stringify({ name: "draft name" }));
    renderManager();
    expect(screen.getByTestId("name")).toHaveTextContent("draft name");
    expect(screen.getByTestId("integrations")).toHaveTextContent("0");
  });

  it("fills the argument overrides of integrations in an older draft", () => {
    sessionStorage.setItem(
      KEY,
      JSON.stringify({
        name: "draft name",
        integrations: [
          {
            integration_id: 7,
            integration_name: "Visitors",
            default: "inherit",
            actions: {},
          },
        ],
      })
    );
    renderManager();
    expect(screen.getByTestId("integrations")).toHaveTextContent("1");
    expect(screen.getByTestId("overrides")).toHaveTextContent("0");
  });

  it("leaves the form untouched when there is no stored draft", () => {
    renderManager();
    expect(screen.getByTestId("name").textContent).toBe("");
  });

  it("clearRef cancels a pending debounced write before removing the draft", () => {
    const { clearRef } = renderManager();

    fireEvent.click(screen.getByText("edit"));
    act(() => {
      clearRef.current?.();
    });
    act(() => {
      jest.advanceTimersByTime(300);
    });

    expect(sessionStorage.getItem(KEY)).toBeNull();
  });
});
