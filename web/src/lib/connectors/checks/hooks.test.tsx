import type { CredentialRef } from "@/lib/credentials/types";
import { act, renderHook, waitFor } from "@testing-library/react";
import { SWRConfig } from "swr";
import { Formik, useFormikContext } from "formik";
import type { ReactNode } from "react";
import {
  DRAFT_RUN_CLIENT_DEADLINE_MS,
  useConnectorChecks,
} from "@/lib/connectors/checks/hooks";
import { errorHandlingFetchWith, FetchError } from "@/lib/fetcher";
import {
  cancelDraftCheckRun,
  fetchDraftCheckPlan,
  startDraftCheckRun,
  startPairEditCheckRun,
} from "@/lib/connectors/checks/svc";
import type {
  DraftCheckPlan,
  DraftCheckRunSnapshot,
  DraftCheckState,
} from "@/lib/connectors/checks/types";
import { ValidSources } from "@/lib/connectors/types/source";

jest.mock("@/lib/connectors/checks/svc", () => ({
  startDraftCheckRun: jest.fn(),
  startPairEditCheckRun: jest.fn(),
  fetchDraftCheckPlan: jest.fn(),
  cancelDraftCheckRun: jest.fn(async () => undefined),
}));
// A run fetch returns what the latest start request returned.
jest.mock("@/lib/fetcher", () => ({
  ...jest.requireActual("@/lib/fetcher"),
  errorHandlingFetchWith: jest.fn(async () => {
    const { startDraftCheckRun, startPairEditCheckRun } = jest.requireMock(
      "@/lib/connectors/checks/svc"
    );
    return (
      startDraftCheckRun.mock.results.at(-1)?.value ??
      startPairEditCheckRun.mock.results.at(-1)?.value
    );
  }),
}));
// No credential-bound fields: the credential alone binds a result. Every form
// value is part of what a run checks.
jest.mock("@/lib/connectors/connectors", () => ({
  useConnectorConfiguration: () => ({ values: [], advanced_values: [] }),
}));
jest.mock("@/lib/connectors/utils", () => ({
  splitCredentialBoundFields: () => ({ values: [], advancedValues: [] }),
}));
jest.mock("@/lib/connectors/checks/formState", () => ({
  connectorFormState: (
    _source: unknown,
    _configuration: unknown,
    values: unknown
  ) => values,
  withCredentialConfig: (_configuration: unknown, values: unknown) => values,
}));

const startMock = startDraftCheckRun as jest.MockedFunction<
  typeof startDraftCheckRun
>;
const pairStartMock = startPairEditCheckRun as jest.MockedFunction<
  typeof startPairEditCheckRun
>;
const planMock = fetchDraftCheckPlan as jest.MockedFunction<
  typeof fetchDraftCheckPlan
>;

function check(
  overrides: Partial<DraftCheckState> & Pick<DraftCheckState, "state">
): DraftCheckState {
  return {
    check_id: "auth",
    display_name: "Auth",
    capability: "indexing",
    required: true,
    message: "",
    missing_fields: [],
    invalid_fields: [],
    remediation: null,
    docs_link: null,
    duration_ms: null,
    from_cache: false,
    validates_binding: false,
    is_fallback: false,
    summary: null,
    description: null,
    error_kind: null,
    not_run_reason: null,
    reports_field: null,
    findings: [],
    ...overrides,
  };
}

function run(
  checks: DraftCheckState[],
  status: DraftCheckRunSnapshot["status"] = "completed"
): DraftCheckRunSnapshot {
  return {
    run_id: "run-1",
    draft_key: "draft",
    source: ValidSources.Confluence,
    credential_id: 1,
    access_type: "public",
    status,
    form_errors: {},
    unknown_fields: [],
    checks,
  };
}

function plan(checks: DraftCheckState[]): DraftCheckPlan {
  return {
    source: ValidSources.Confluence,
    access_type: "public",
    form_errors: {},
    unknown_fields: [],
    checks,
  };
}

const BINDING = check({
  check_id: "sign_in",
  state: "pending",
  validates_binding: true,
});
const CONTENT = check({ check_id: "space", state: "waiting" });

function wrapper({ children }: { children: ReactNode }) {
  return (
    <SWRConfig value={{ provider: () => new Map() }}>
      <Formik initialValues={{}} onSubmit={() => {}}>
        {() => children}
      </Formik>
    </SWRConfig>
  );
}

function refFor(credentialId: number | null): CredentialRef | null {
  return credentialId === null ? null : { credential_id: credentialId };
}

function renderChecks(credentialId: number | null = 1) {
  return renderHook(
    (props: { credentialId: number | null }) => ({
      checks: useConnectorChecks({
        source: ValidSources.Confluence,
        credential: refFor(props.credentialId),
      }),
      form: useFormikContext<Record<string, unknown>>(),
    }),
    { initialProps: { credentialId }, wrapper }
  );
}

beforeEach(() => {
  startMock.mockReset();
  pairStartMock.mockReset();
  planMock.mockReset();
  planMock.mockResolvedValue(plan([BINDING, CONTENT]));
});

it("runs nothing until begin, and resets when the credential changes", async () => {
  startMock.mockResolvedValue(
    run([check({ ...BINDING, state: "passed" }), CONTENT])
  );
  const { result, rerender } = renderChecks();

  expect(result.current.checks.status).toBe("notStarted");
  act(() => result.current.checks.begin());
  await waitFor(() => expect(result.current.checks.status).toBe("passed"));

  rerender({ credentialId: 2 });
  expect(result.current.checks.status).toBe("notStarted");
  expect(result.current.checks.formUnlocked).toBe(false);
  expect(startMock).toHaveBeenCalledTimes(1);
});

it("unlocks the form once the binding checks pass, before Create can run", async () => {
  startMock.mockResolvedValue(
    run([check({ ...BINDING, state: "passed" }), CONTENT])
  );
  const { result } = renderChecks();
  await waitFor(() => expect(result.current.checks.plan).toBeDefined());
  expect(result.current.checks.formUnlocked).toBe(false);

  act(() => result.current.checks.begin());

  // The content check still waits for its field, so Create stays locked.
  await waitFor(() => expect(result.current.checks.formUnlocked).toBe(true));
  expect(result.current.checks.createReady).toBe(false);
});

it("gates the form on the binding checks the run found, not the plan's", async () => {
  // Planned with an empty form, the plain sign-in check applies. The run's
  // form picks the scoped sign-in instead, and that check failed.
  startMock.mockResolvedValue(
    run([
      check({ ...BINDING, state: "not_applicable" }),
      check({
        check_id: "scoped_sign_in",
        state: "failed",
        validates_binding: true,
      }),
      CONTENT,
    ])
  );
  const { result } = renderChecks();
  act(() => result.current.checks.begin());

  await waitFor(() => expect(result.current.checks.status).toBe("failed"));
  expect(result.current.checks.formUnlocked).toBe(false);
});

it("unlocks the form without a run when no check validates the binding", async () => {
  planMock.mockResolvedValue(plan([CONTENT]));
  const { result } = renderChecks();

  await waitFor(() => expect(result.current.checks.formUnlocked).toBe(true));
  expect(result.current.checks.createReady).toBe(false);
  expect(startMock).not.toHaveBeenCalled();
});

it("lets Create run without a run when no required check applies", async () => {
  planMock.mockResolvedValue(
    plan([
      check({ check_id: "optional", required: false, state: "pending" }),
      check({ check_id: "sync", state: "not_applicable" }),
    ])
  );
  const { result } = renderChecks();

  await waitFor(() => expect(result.current.checks.createReady).toBe(true));
});

it("lets Create run once required checks pass, while optional ones still run", async () => {
  startMock.mockResolvedValue(
    run(
      [
        check({ ...BINDING, state: "passed" }),
        check({ ...CONTENT, state: "passed" }),
        check({ check_id: "discovery", required: false, state: "running" }),
      ],
      "running"
    )
  );
  const { result } = renderChecks();
  act(() => result.current.checks.begin());

  await waitFor(() => expect(result.current.checks.createReady).toBe(true));
});

it("holds Create while a required check still runs", async () => {
  startMock.mockResolvedValue(
    run(
      [
        check({ ...BINDING, state: "passed" }),
        check({ ...CONTENT, state: "running" }),
      ],
      "running"
    )
  );
  const { result } = renderChecks();
  act(() => result.current.checks.begin());

  await waitFor(() => expect(result.current.checks.formUnlocked).toBe(true));
  expect(result.current.checks.createReady).toBe(false);
});

it("ignores non-required failures and unverified checks for Create", async () => {
  startMock.mockResolvedValue(
    run([
      check({ ...BINDING, state: "passed" }),
      check({ ...CONTENT, state: "indeterminate" }),
      check({ check_id: "optional", required: false, state: "failed" }),
    ])
  );
  const { result } = renderChecks();
  act(() => result.current.checks.begin());

  await waitFor(() => expect(result.current.checks.createReady).toBe(true));
  expect(result.current.checks.status).toBe("passed");
});

it("needs a run of the current form before Create", async () => {
  startMock.mockResolvedValue(
    run([
      check({ ...BINDING, state: "passed" }),
      check({ ...CONTENT, state: "passed" }),
    ])
  );
  const { result } = renderChecks();
  act(() => result.current.checks.begin());
  await waitFor(() => expect(result.current.checks.createReady).toBe(true));

  await act(() => result.current.form.setFieldValue("space", "ENG"));
  expect(result.current.checks.createReady).toBe(false);
  expect(result.current.checks.needsRun).toBe(true);

  act(() => result.current.checks.refresh());
  await waitFor(() => expect(result.current.checks.createReady).toBe(true));
  expect(startMock).toHaveBeenCalledTimes(2);
  expect(startMock.mock.calls[1]?.[0].form_state).toEqual({ space: "ENG" });
});

it("reports failedToRun when the start request or the run fails", async () => {
  startMock.mockRejectedValueOnce(new Error("boom"));
  const { result } = renderChecks();
  act(() => result.current.checks.begin());
  await waitFor(() => expect(result.current.checks.status).toBe("failedToRun"));

  startMock.mockResolvedValueOnce(
    run([check({ state: "running" })], "failed_to_run")
  );
  act(() => result.current.checks.rerun());
  await waitFor(() => expect(result.current.checks.status).toBe("failedToRun"));
  expect(result.current.checks.inProgressCount).toBe(0);
  expect(result.current.checks.createReady).toBe(false);
});

it("shares one session between every caller for the source", async () => {
  startMock.mockResolvedValue(run([check({ ...BINDING, state: "passed" })]));
  const { result } = renderHook(
    () => [
      useConnectorChecks({
        source: ValidSources.Confluence,
        credential: refFor(1),
      }),
      useConnectorChecks({
        source: ValidSources.Confluence,
        credential: refFor(1),
      }),
    ],
    { wrapper }
  );

  act(() => result.current[0]!.begin());
  await waitFor(() => expect(result.current[1]!.formUnlocked).toBe(true));
  expect(startMock).toHaveBeenCalledTimes(1);
});

it("sends a typed account's values with its first run, then names its draft", async () => {
  startMock.mockResolvedValue({
    ...run([check({ ...BINDING, state: "passed" }), CONTENT]),
    credential_id: 7,
  });
  const typed: CredentialRef = { credential_json: { api_token: "token" } };
  const { result } = renderHook(
    () =>
      useConnectorChecks({
        source: ValidSources.Confluence,
        credential: typed,
      }),
    { wrapper }
  );

  act(() => result.current.begin());
  await waitFor(() => expect(result.current.status).toBe("passed"));
  expect(startMock).toHaveBeenLastCalledWith(
    expect.objectContaining({ credential_json: { api_token: "token" } })
  );
  expect(startMock.mock.lastCall?.[0]).not.toHaveProperty("credential_id");

  act(() => result.current.rerun());
  await waitFor(() => expect(startMock).toHaveBeenCalledTimes(2));
  expect(startMock.mock.lastCall?.[0]).toHaveProperty("credential_id", 7);
  expect(startMock.mock.lastCall?.[0]).not.toHaveProperty("credential_json");
});

it("cancels a run whose start answers after a newer start", async () => {
  let answerFirst: (snapshot: DraftCheckRunSnapshot) => void = () => {};
  const passed = run([check({ ...BINDING, state: "passed" }), CONTENT]);
  startMock
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          answerFirst = resolve;
        })
    )
    .mockResolvedValueOnce({ ...passed, run_id: "run-2" });
  const { result } = renderChecks();

  act(() => result.current.checks.begin());
  await waitFor(() => expect(startMock).toHaveBeenCalledTimes(1));
  act(() => result.current.checks.rerun());
  await waitFor(() => expect(result.current.checks.status).toBe("passed"));

  await act(async () => answerFirst({ ...passed, run_id: "run-1" }));
  await waitFor(() =>
    expect(jest.mocked(cancelDraftCheckRun)).toHaveBeenCalledWith("run-1")
  );
  expect(jest.mocked(cancelDraftCheckRun)).not.toHaveBeenCalledWith("run-2");
});

it("runs the checks of an edit form as dry runs of the pair", async () => {
  pairStartMock.mockResolvedValue(
    run([check({ ...BINDING, state: "passed" }), CONTENT])
  );
  const { result } = renderHook(
    () =>
      useConnectorChecks({
        source: ValidSources.Confluence,
        credential: refFor(1),
        ccPairId: 3,
      }),
    { wrapper }
  );

  act(() => result.current.begin());
  await waitFor(() => expect(result.current.status).toBe("passed"));
  expect(startMock).not.toHaveBeenCalled();
  expect(pairStartMock).toHaveBeenCalledWith(3, {
    connector_specific_config: {},
    access_type: "public",
    credential_id: 1,
    rerun: "none",
  });
});

it("runs a typed account of an edit form as a draft", async () => {
  startMock.mockResolvedValue(run([check({ ...BINDING, state: "passed" })]));
  const { result } = renderHook(
    () =>
      useConnectorChecks({
        source: ValidSources.Confluence,
        credential: { credential_json: { token: "typed" } },
        ccPairId: 3,
      }),
    { wrapper }
  );

  act(() => result.current.begin());
  await waitFor(() => expect(startMock).toHaveBeenCalledTimes(1));
  expect(pairStartMock).not.toHaveBeenCalled();
});

it("lets the checks start again after another tab supersedes the run", async () => {
  pairStartMock.mockResolvedValue(run([BINDING, CONTENT], "superseded"));
  const { result } = renderHook(
    () =>
      useConnectorChecks({
        source: ValidSources.Confluence,
        credential: refFor(1),
        ccPairId: 3,
      }),
    { wrapper }
  );

  act(() => result.current.begin());
  await waitFor(() => expect(pairStartMock).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(result.current.status).toBe("notStarted"));
});

it("shows the server's reason when it refuses the start", async () => {
  const detail = "Credential 1 is shared with you.";
  startMock.mockRejectedValueOnce(
    new FetchError("refused", 403, { error_code: "UNAUTHORIZED", detail })
  );
  const { result } = renderChecks();
  act(() => result.current.checks.begin());

  await waitFor(() => expect(result.current.checks.status).toBe("failedToRun"));
  expect(result.current.checks.failure).toEqual({ kind: "refused", detail });
});

it("fails to run, and stops polling, when polling the run fails", async () => {
  startMock.mockResolvedValue(run([BINDING, CONTENT], "running"));
  const fetcher = jest.mocked(errorHandlingFetchWith);
  fetcher.mockRejectedValueOnce(new FetchError("gone", 404, null));
  const { result } = renderChecks();
  act(() => result.current.checks.begin());

  await waitFor(() => expect(result.current.checks.status).toBe("failedToRun"));
  expect(result.current.checks.failure).toEqual({ kind: "lost" });
  expect(result.current.checks.inProgressCount).toBe(0);
  const calls: number = fetcher.mock.calls.length;
  await act(() => new Promise((resolve) => setTimeout(resolve, 2000)));
  expect(fetcher.mock.calls.length).toBe(calls);
});

it("fails to run once a running run passes the client deadline", async () => {
  startMock.mockResolvedValue(run([BINDING, CONTENT], "running"));
  const { result } = renderChecks();
  act(() => result.current.checks.begin());
  await waitFor(() => expect(result.current.checks.status).toBe("running"));

  const now: number = Date.now();
  const clock = jest
    .spyOn(Date, "now")
    .mockReturnValue(now + DRAFT_RUN_CLIENT_DEADLINE_MS + 1);
  try {
    await waitFor(
      () => expect(result.current.checks.status).toBe("failedToRun"),
      { timeout: 3000 }
    );
    expect(result.current.checks.failure).toEqual({ kind: "lost" });
  } finally {
    clock.mockRestore();
  }
});

it("shows a run that finished while the tab slept past the client deadline", async () => {
  startMock.mockResolvedValue(run([BINDING, CONTENT], "running"));
  const { result } = renderChecks();
  act(() => result.current.checks.begin());
  await waitFor(() => expect(result.current.checks.status).toBe("running"));

  const fetcher = jest.mocked(errorHandlingFetchWith);
  const replayLatestStart = fetcher.getMockImplementation();
  fetcher.mockResolvedValue(
    run([check({ ...BINDING, state: "passed" }), CONTENT])
  );
  const now: number = Date.now();
  const clock = jest
    .spyOn(Date, "now")
    .mockReturnValue(now + DRAFT_RUN_CLIENT_DEADLINE_MS + 1);
  try {
    await waitFor(() => expect(result.current.checks.status).toBe("passed"), {
      timeout: 3000,
    });
    expect(result.current.checks.failure).toBeNull();
  } finally {
    clock.mockRestore();
    fetcher.mockImplementation(replayLatestStart);
  }
});

it("fails to run when a poll does not settle in time", async () => {
  startMock.mockResolvedValue(run([BINDING, CONTENT], "running"));
  // Stands in for the poll timeout, so the test can end the request.
  const timeout = new AbortController();
  const timeoutSpy = jest
    .spyOn(AbortSignal, "timeout")
    .mockReturnValue(timeout.signal);
  const fetcher = jest.mocked(errorHandlingFetchWith);
  const replayLatestStart = fetcher.getMockImplementation();
  fetcher.mockClear();
  fetcher.mockImplementation(
    (_url: string, init?: RequestInit) =>
      new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () =>
          reject(init.signal?.reason)
        );
      })
  );
  try {
    const { result } = renderChecks();
    act(() => result.current.checks.begin());
    await waitFor(() => expect(fetcher).toHaveBeenCalled());
    expect(result.current.checks.status).toBe("running");

    act(() => timeout.abort(new DOMException("timed out", "TimeoutError")));

    await waitFor(() =>
      expect(result.current.checks.status).toBe("failedToRun")
    );
    expect(result.current.checks.failure).toEqual({ kind: "lost" });
  } finally {
    timeoutSpy.mockRestore();
    fetcher.mockImplementation(replayLatestStart);
  }
});

it("cancels a running run and returns to the start prompt", async () => {
  startMock.mockResolvedValue(run([BINDING, CONTENT], "running"));
  const { result } = renderChecks();
  expect(result.current.checks.cancel).toBeNull();
  act(() => result.current.checks.begin());
  await waitFor(() => expect(result.current.checks.cancel).not.toBeNull());

  const cancel = result.current.checks.cancel;
  await act(async () => {
    await cancel?.();
  });

  expect(jest.mocked(cancelDraftCheckRun)).toHaveBeenCalledWith("run-1");
  expect(result.current.checks.status).toBe("notStarted");
  expect(result.current.checks.cancel).toBeNull();
});
