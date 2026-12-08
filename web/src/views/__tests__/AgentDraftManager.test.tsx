import { render, screen, act, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import { Formik, useFormikContext } from "formik";
import { AgentDraftManager } from "@/views/AgentEditorPage/page";
import { draftKey, useDraft } from "@/hooks/useDraft";

const KEY = draftKey("agent-editor", "new");

function FormReadout() {
  const { values, setFieldValue } = useFormikContext<{
    name: string;
    integrations?: string[];
  }>();
  return (
    <>
      <div data-testid="name">{values.name}</div>
      <div data-testid="integrations">
        {values.integrations?.length ?? "missing"}
      </div>
      <button onClick={() => setFieldValue("name", "edited")}>edit</button>
    </>
  );
}

interface HarnessProps {
  onClear: (clear: () => void) => void;
}

function Harness({ onClear }: HarnessProps) {
  const draftStore = useDraft<Record<string, unknown>>({ key: KEY });
  onClear(draftStore.clear);
  return (
    <Formik
      initialValues={{ name: "", integrations: [] }}
      onSubmit={() => {}}
      validateOnChange={false}
      validateOnBlur={false}
      validateOnMount={false}
    >
      <>
        <AgentDraftManager draftStore={draftStore} />
        <FormReadout />
      </>
    </Formik>
  );
}

function renderManager() {
  let clear: (() => void) | null = null;
  const utils = render(
    <Harness
      onClear={(fn) => {
        clear = fn;
      }}
    />
  );
  return { ...utils, clear: () => clear?.() };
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

  it("leaves the form untouched when there is no stored draft", () => {
    renderManager();
    expect(screen.getByTestId("name").textContent).toBe("");
  });

  it("clear cancels a pending debounced write before removing the draft", () => {
    const { clear } = renderManager();

    fireEvent.click(screen.getByText("edit"));
    act(() => {
      clear();
    });
    act(() => {
      jest.advanceTimersByTime(300);
    });

    expect(sessionStorage.getItem(KEY)).toBeNull();
  });
});
