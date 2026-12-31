import { createRef } from "react";
import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import { Formik, useFormikContext } from "formik";
import {
  AgentDraftManager,
  KnowledgeFields,
} from "@/sections/agents/editor/AgentFields";
import { draftKey } from "@/hooks/useDraft";
import { agentFormValues } from "@/sections/agents/editor/agentForm";
import type { useProjectsContext } from "@/lib/projects/providers";

type BeginUpload = ReturnType<typeof useProjectsContext>["beginUpload"];

let mockBeginUpload: BeginUpload;
jest.mock("@/lib/projects/providers", () => ({
  useProjectsContext: () => ({
    allRecentFiles: [],
    beginUpload: (...args: Parameters<BeginUpload>) => mockBeginUpload(...args),
  }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ vectorDbEnabled: true }),
}));
jest.mock("@/app/admin/documents/sets/hooks", () => ({
  useDocumentSets: () => ({ data: [] }),
}));
let mockUpload: (event: { target: { files: File[] } }) => void = () => {};
jest.mock("@/sections/knowledge/AgentKnowledgePane", () => ({
  __esModule: true,
  default: (props: {
    selectedFileIds: string[];
    onUploadChange: (event: { target: { files: File[] } }) => void;
  }) => {
    mockUpload = props.onUploadChange;
    return <p data-testid="file-ids">{props.selectedFileIds.join(",")}</p>;
  },
}));

test("a file whose upload ends before the next render stays in the form", async () => {
  let finish: () => void = () => {};
  mockBeginUpload = async (_files, _project, onSuccess) => {
    finish = () =>
      onSuccess?.({
        user_files: [{ id: "final-1", temp_id: "temp_1" }],
        rejected_files: [],
      } as unknown as Parameters<NonNullable<typeof onSuccess>>[0]);
    return [{ id: "temp_1" }] as unknown as Awaited<ReturnType<BeginUpload>>;
  };
  render(
    <Formik initialValues={agentFormValues(undefined, {})} onSubmit={jest.fn()}>
      <KnowledgeFields />
    </Formik>
  );

  // The upload ends in the same task as its start: no render in between.
  await act(async () => {
    mockUpload({ target: { files: [new File(["text"], "notes.txt")] } });
    await Promise.resolve();
    await Promise.resolve();
    finish();
  });

  expect(screen.getByTestId("file-ids")).toHaveTextContent("final-1");
});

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
  const clearRef = createRef<(() => void) | null>();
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
