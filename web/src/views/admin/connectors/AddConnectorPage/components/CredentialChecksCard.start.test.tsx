/**
 * The first run of the checks completes the account step, so the card calls
 * `onStart`. The page header can also start that run, so the card reacts to
 * the start, not to a click on its own prompt.
 */
import { render, screen, setupUser } from "@tests/setup/test-utils";
import CredentialChecksCard from "@/views/admin/connectors/AddConnectorPage/components/CredentialChecksCard";
import {
  NO_CHECKS,
  type UseConnectorChecksResult,
} from "@/lib/connectors/checks/hooks";
import type { ConnectorChecksStatus } from "@/lib/connectors/checks/types";
import { ValidSources } from "@/lib/connectors/types/source";

const mockChecks: { current: UseConnectorChecksResult } = {
  current: checksWith("notStarted"),
};

jest.mock("@/lib/connectors/checks/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/connectors/checks/hooks")>(
    "@/lib/connectors/checks/hooks"
  ),
  useConnectorChecks: () => mockChecks.current,
  useResetChecksOnCredentialChange: () => {},
  useConnectorChecksAutoRun: () => {},
}));

jest.mock("@/lib/settings/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/settings/hooks")>(
    "@/lib/settings/hooks"
  ),
  useSettings: () => ({ appName: "Onyx" }),
}));

function checksWith(status: ConnectorChecksStatus): UseConnectorChecksResult {
  return {
    status,
    plan: undefined,
    formUnlocked: true,
    createReady: false,
    needsRun: false,
    formKey: "form",
    results: [],
    openChecks: [],
    inProgressCount: 0,
    expectedCount: 0,
    stateCounts: NO_CHECKS,
    begin: jest.fn(),
    rerun: jest.fn(),
    refresh: jest.fn(),
    skipCheck: jest.fn(),
    runCheck: jest.fn(),
    failure: null,
    cancel: null,
  };
}

function card(onStart: () => void) {
  return (
    <CredentialChecksCard
      source={ValidSources.Confluence}
      credential={{ credential_id: 1 }}
      locked={false}
      onStart={onStart}
    />
  );
}

function renderCard(onStart: () => void) {
  return render(card(onStart));
}

beforeEach(() => {
  mockChecks.current = checksWith("notStarted");
});

test("a first run started outside the card completes the account step", () => {
  const onStart = jest.fn();
  const { rerender } = renderCard(onStart);
  expect(onStart).not.toHaveBeenCalled();

  // The page header started the run; the card sees only the new status.
  mockChecks.current = checksWith("running");
  rerender(card(onStart));

  expect(onStart).toHaveBeenCalledTimes(1);
});

test("the prompt's Start Checks starts the run", async () => {
  const user = setupUser();
  renderCard(jest.fn());

  await user.click(screen.getByRole("button", { name: "Start Checks" }));

  expect(mockChecks.current.begin).toHaveBeenCalledTimes(1);
});

test("a card that mounts on a running run does not fold the accounts", () => {
  mockChecks.current = checksWith("running");
  const onStart = jest.fn();
  renderCard(onStart);

  expect(onStart).not.toHaveBeenCalled();
});
