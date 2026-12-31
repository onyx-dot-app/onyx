import type { PageRequestsReview } from "@onyx-ai/shared/api";
import { toast } from "@opal/layouts";
import {
  act,
  deferred,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import {
  makePageRequest,
  makePageRequestsReview,
} from "@tests/setup/pageRequestsTestUtils";
import messages from "@/i18n/messages/en.json";
import type { MemberIntegration } from "@/lib/integrations/types";
import PageRequestsAccessModal from "@/sections/hosted-pages/PageRequestsAccessModal";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const REQUESTS = `/api/chat/pages/${ARTIFACT_ID}/requests`;
const APPROVE = `${REQUESTS}/approve`;
const MEMBERS = "/api/integrations";
// How long Allow takes no press after the dialog shows.
const ALLOW_ARMS_AFTER_MS = 1000;
const copy = messages.chat.hostedPage.requestsAccess;
const stopped = messages.chat.hostedPage.dataRequest.error.stopped;
const ALLOW = { name: copy.allowButton.label };
const SKIP = { name: copy.skipButton.label };
const CONNECT = { name: "Connect GitHub" };
const ASK_ADMIN = "Ask your admin for access.";
const GITHUB_REQUESTS = { name: "Data requests of GitHub" };
const APP_STATES = /^(Connected|Not connected|Not available)$/;

// The user's own sign-in is missing, and Connect starts it.
const GITHUB = makeMemberIntegration({ id: 1, name: "GitHub" });
const GITHUB_ON = makeMemberIntegration({
  id: 1,
  name: "GitHub",
  status: {
    state: "connected",
    reason: null,
    uses_organization_connection: true,
  },
  access: makeAccess({ state: "connected", reason: null }),
});
// The organization's connection works, and the user turned the app off.
const GITHUB_OFF = makeMemberIntegration({
  ...GITHUB_ON,
  access: makeAccess({ reason: "turned_off", user_enabled: false }),
});

const NEEDS_SIGN_IN = makePageRequest({ cause: "not_connected" });
const NOT_ALLOWED = makePageRequestsReview({ approved: false });
const ALLOWED = makePageRequestsReview();
// A request as the server sends it when it hides the app and the action.
const HIDDEN = { integration_id: null, app: null, action: null, arguments: {} };

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

describe("PageRequestsAccessModal", () => {
  beforeEach(() => jest.useFakeTimers());

  afterEach(() => {
    jest.useRealTimers();
    jest.restoreAllMocks();
  });

  const user = () => setupUser({ advanceTimers: jest.advanceTimersByTime });

  /** Lets `ms` pass on the dialog's clock. */
  function advance(ms: number) {
    act(() => {
      jest.advanceTimersByTime(ms);
    });
  }

  /** Shows the question of `review` to a user with the apps of
   * GET /api/integrations, once that list is here. No time passes. */
  async function renderModal(
    review: PageRequestsReview,
    routes: Parameters<typeof mockFetch>[0] = {}
  ) {
    const done = jest.fn();
    const fetchMock = mockFetch({ [MEMBERS]: [GITHUB_ON], ...routes });
    render(
      <PageRequestsAccessModal
        ask={{ artifactId: ARTIFACT_ID, review, done }}
      />
    );
    const dialog = within(await screen.findByRole("dialog"));
    await act(async () => {});
    return { dialog, done, fetchMock };
  }

  /** Presses Allow once it takes a press. */
  async function pressAllow(dialog: ReturnType<typeof within>) {
    advance(ALLOW_ARMS_AFTER_MS);
    await user().click(dialog.getByRole("button", ALLOW));
  }

  /** The routes of a user who turned GitHub off and turns it on again with
   * Connect. `after` is the review that the page has then. */
  function connectRoutes(after: PageRequestsReview) {
    let members = [GITHUB_OFF];
    return {
      [MEMBERS]: () => members,
      // PUT /api/integrations/{id}/enabled
      "PUT /api/integrations/1/enabled": () => {
        members = [GITHUB_ON];
        return GITHUB_ON;
      },
      // GET /api/chat/pages/{id}/requests
      [REQUESTS]: after,
    };
  }

  test("a list that the user did not allow shows each app with its requests on screen, with no press on a fold", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({
        approved: false,
        requests: [
          makePageRequest(),
          makePageRequest({
            name: "tickets",
            integration_id: 2,
            app: "Linear",
            action: "List tickets",
            arguments: {},
          }),
          makePageRequest({
            name: "pull_requests",
            action: "List pull requests",
            arguments: {},
          }),
        ],
      })
    );
    expect(dialog.getByText(copy.allow.title)).toBeVisible();
    expect(dialog.getByText("GitHub")).toBeVisible();
    expect(dialog.getByText("Linear")).toBeVisible();

    const github = within(
      dialog.getByRole("list", GITHUB_REQUESTS)
    ).getAllByRole("listitem");
    expect(github).toHaveLength(2);
    expect(github[0]).toHaveTextContent("open_issues");
    expect(github[0]).toHaveTextContent("List issues in GitHub");
    expect(github[0]).toHaveTextContent("onyx");
    expect(github[1]).toHaveTextContent("pull_requests");
    expect(github[1]).toHaveTextContent("List pull requests in GitHub");
    const linear = within(
      dialog.getByRole("list", { name: "Data requests of Linear" })
    ).getAllByRole("listitem");
    expect(linear).toHaveLength(1);
    expect(linear[0]).toHaveTextContent("tickets");
    expect(linear[0]).toHaveTextContent("List tickets in Linear");
    // The count of each app's requests is on its fold, which is open.
    expect(dialog.getByRole("button", { name: "2 requests" })).toHaveAttribute(
      "aria-expanded",
      "true"
    );
    expect(dialog.getByRole("button", { name: "1 request" })).toHaveAttribute(
      "aria-expanded",
      "true"
    );
  });

  test("an allowed list keeps the requests of each app under a fold", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({ requests: [NEEDS_SIGN_IN] }),
      { [MEMBERS]: [GITHUB] }
    );
    const fold = dialog.getByRole("button", { name: "1 request" });
    expect(fold).toHaveAttribute("aria-expanded", "false");
    expect(dialog.queryByRole("list")).toBeNull();
    expect(dialog.queryByText("open_issues")).toBeNull();

    await user().click(fold);
    expect(
      within(dialog.getByRole("list", GITHUB_REQUESTS)).getByText("open_issues")
    ).toBeVisible();
  });

  test("shows an app's name without the bidi controls that the app put in it", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({
        approved: false,
        requests: [makePageRequest({ app: "Git\u202EHub" })],
      })
    );
    expect(dialog.getByText("GitHub")).toBeVisible();
    expect(dialog.getByRole("list", GITHUB_REQUESTS)).toHaveTextContent(
      "List issues in GitHub"
    );
    expect(screen.getByRole("dialog").textContent).not.toMatch(
      /[\u202A-\u202E\u2066-\u2069]/
    );
  });

  test("an app that the user can connect has Connect in its row", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({ approved: false, requests: [NEEDS_SIGN_IN] }),
      { [MEMBERS]: [GITHUB] }
    );
    expect(dialog.getByRole("button", CONNECT)).toBeEnabled();
    expect(dialog.getByText("Not connected")).toBeVisible();
  });

  test("an app that the user has connected has no Connect and no reason", async () => {
    const { dialog } = await renderModal(NOT_ALLOWED);
    expect(dialog.getByText("Connected")).toBeVisible();
    expect(dialog.queryByRole("button", { name: /^Connect/ })).toBeNull();
    expect(dialog.queryByText(ASK_ADMIN)).toBeNull();
  });

  test("an app that is not in the user's list shows its name and its requests, with no state, Connect or reason", async () => {
    const { dialog } = await renderModal(NOT_ALLOWED, { [MEMBERS]: [] });
    expect(dialog.getByText("GitHub")).toBeVisible();
    expect(dialog.getByRole("list", GITHUB_REQUESTS)).toHaveTextContent(
      "open_issues"
    );
    expect(dialog.queryByText(APP_STATES)).toBeNull();
    expect(dialog.queryByRole("button", { name: /^Connect/ })).toBeNull();
    expect(dialog.queryByText(ASK_ADMIN)).toBeNull();
  });

  test("an app's row has no state while the user's list loads, and its state after", async () => {
    const members = deferred<MemberIntegration[]>();
    const { dialog } = await renderModal(
      makePageRequestsReview({ approved: false, requests: [NEEDS_SIGN_IN] }),
      { [MEMBERS]: () => members.promise }
    );
    expect(dialog.getByText("GitHub")).toBeVisible();
    expect(dialog.queryByText(APP_STATES)).toBeNull();
    expect(dialog.queryByRole("button", { name: /^Connect/ })).toBeNull();
    expect(dialog.queryByText(ASK_ADMIN)).toBeNull();

    members.resolve([GITHUB]);
    expect(await dialog.findByText("Not connected")).toBeVisible();
    expect(dialog.getByRole("button", CONNECT)).toBeEnabled();
  });

  test("a request that Connect does not fix says why, and one that it fixes leaves that to its app's row", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({
        approved: false,
        requests: [
          NEEDS_SIGN_IN,
          makePageRequest({ name: "pull_requests", cause: "policy" }),
        ],
      }),
      { [MEMBERS]: [GITHUB] }
    );
    const [signIn, blocked] = within(
      dialog.getByRole("list", GITHUB_REQUESTS)
    ).getAllByRole("listitem");
    expect(signIn).toHaveTextContent("open_issues");
    expect(signIn).not.toHaveTextContent(stopped.notConnected);
    expect(blocked).toHaveTextContent(stopped.policy);
  });

  test("the requests of apps that the user cannot use show as one row with their count and the reason, and nothing of what they read", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({
        approved: false,
        requests: [
          makePageRequest(),
          makePageRequest({ ...HIDDEN, name: "deals", cause: "no_access" }),
          // The server hides these. The row shows none of them in any case.
          makePageRequest({
            name: "invoices",
            integration_id: null,
            app: "Salesforce",
            action: "List invoices",
            arguments: { account: "acme" },
            cause: "no_access",
          }),
        ],
      })
    );
    expect(dialog.getAllByText(copy.app.noAccess)).toHaveLength(1);
    expect(dialog.getByText("2 requests")).toBeVisible();
    expect(dialog.getByText(ASK_ADMIN)).toBeVisible();
    // The row has no fold and no list: only GitHub's requests show.
    expect(dialog.queryByRole("button", { name: "2 requests" })).toBeNull();
    expect(dialog.getAllByRole("list")).toEqual([
      dialog.getByRole("list", GITHUB_REQUESTS),
    ]);
    expect(dialog.queryByText(copy.app.gone)).toBeNull();
    for (const text of [
      "deals",
      "invoices",
      "Salesforce",
      "List invoices",
      "acme",
    ])
      expect(screen.getByRole("dialog")).not.toHaveTextContent(text);
  });

  test("the requests whose action is gone show as one row with their count, and no reason, fold or list", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({
        approved: false,
        requests: [
          makePageRequest({
            ...HIDDEN,
            name: "old_report",
            cause: "action_unavailable",
          }),
          makePageRequest({
            ...HIDDEN,
            name: "older_report",
            cause: "action_unavailable",
          }),
        ],
      })
    );
    expect(dialog.getAllByText(copy.app.gone)).toHaveLength(1);
    expect(dialog.getByText("2 requests")).toBeVisible();
    expect(dialog.queryByRole("button", { name: "2 requests" })).toBeNull();
    expect(dialog.queryByRole("list")).toBeNull();
    expect(dialog.queryByText(ASK_ADMIN)).toBeNull();
    expect(dialog.queryByText(APP_STATES)).toBeNull();
    expect(dialog.queryByText(copy.app.noAccess)).toBeNull();
    expect(screen.getByRole("dialog")).not.toHaveTextContent("old_report");
  });

  test("Allow is disabled when the dialog shows, until a second passed", async () => {
    const { dialog } = await renderModal(NOT_ALLOWED);
    const allow = dialog.getByRole("button", ALLOW);
    expect(allow).toBeDisabled();
    advance(ALLOW_ARMS_AFTER_MS - 1);
    expect(allow).toBeDisabled();
    advance(1);
    expect(allow).toBeEnabled();
  });

  test("a press on Allow in the first second saves nothing and does not end the question", async () => {
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED, {
      // POST /api/chat/pages/{id}/requests/approve
      [`POST ${APPROVE}`]: ALLOWED,
    });
    await user().click(dialog.getByRole("button", ALLOW));
    advance(ALLOW_ARMS_AFTER_MS - 1);
    await user().click(dialog.getByRole("button", ALLOW));
    await act(async () => {});
    expect(fetchMock.mock.calls).toEqual([[MEMBERS]]);
    expect(done).not.toHaveBeenCalled();
    expect(dialog.getByText(copy.allow.title)).toBeVisible();
  });

  test("Allow, after the first second, saves the user's approval of the list that shows and ends the question", async () => {
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED, {
      // POST /api/chat/pages/{id}/requests/approve
      [`POST ${APPROVE}`]: ALLOWED,
    });
    advance(ALLOW_ARMS_AFTER_MS);
    const allow = dialog.getByRole("button", ALLOW);
    expect(allow).toBeEnabled();
    await user().click(allow);

    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(fetchMock).toHaveBeenCalledWith(APPROVE, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ approval_hash: "hash-1" }),
    });
  });

  test("Allow keeps the dialog open while the user can still connect an app", async () => {
    const { dialog, done, fetchMock } = await renderModal(
      makePageRequestsReview({ approved: false, requests: [NEEDS_SIGN_IN] }),
      {
        [MEMBERS]: [GITHUB],
        // POST /api/chat/pages/{id}/requests/approve
        [`POST ${APPROVE}`]: makePageRequestsReview({
          requests: [NEEDS_SIGN_IN],
        }),
      }
    );
    await pressAllow(dialog);

    // The list is allowed, so the dialog asks only for the connection.
    expect(await dialog.findByText(copy.connect.title)).toBeVisible();
    expect(dialog.queryByRole("button", ALLOW)).toBeNull();
    expect(dialog.getByRole("button", CONNECT)).toBeEnabled();
    await waitFor(() => expect(dialog.getByRole("button", SKIP)).toBeEnabled());
    expect(requestBody(fetchMock, "POST", APPROVE)).toEqual({
      approval_hash: "hash-1",
    });
    expect(done).not.toHaveBeenCalled();
  });

  test("Skip ends the question at once and saves nothing", async () => {
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED);
    await user().click(dialog.getByRole("button", SKIP));
    expect(done).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls).toEqual([[MEMBERS]]);
  });

  test("the close button ends the question at once and saves nothing", async () => {
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED);
    await user().click(dialog.getByRole("button", { name: "Close" }));
    // The button and the dialog that it closes each end the question.
    expect(done).toHaveBeenCalled();
    expect(fetchMock.mock.calls).toEqual([[MEMBERS]]);
  });

  test("Escape ends the question and saves nothing", async () => {
    const { done, fetchMock } = await renderModal(NOT_ALLOWED);
    await user().keyboard("{Escape}");
    expect(done).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls).toEqual([[MEMBERS]]);
  });

  test("while Allow saves, the user cannot answer a second time or leave", async () => {
    const saved = deferred<PageRequestsReview>();
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED, {
      // POST /api/chat/pages/{id}/requests/approve
      [`POST ${APPROVE}`]: () => saved.promise,
    });
    await pressAllow(dialog);
    expect(dialog.getByRole("button", ALLOW)).toBeDisabled();
    expect(dialog.getByRole("button", SKIP)).toBeDisabled();
    expect(dialog.queryByRole("button", { name: "Close" })).toBeNull();
    await user().keyboard("{Escape}");
    expect(done).not.toHaveBeenCalled();

    saved.resolve(ALLOWED);
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(
      fetchMock.mock.calls.filter(([url]) => url === APPROVE)
    ).toHaveLength(1);
  });

  test("an Allow of a list that the page no longer has says so and shows the list that it has now", async () => {
    const DETAIL =
      "The artifact has other data requests now. Review them again.";
    const error = jest.spyOn(toast, "error");
    const newList = makePageRequestsReview({
      approved: false,
      approval_hash: "hash-2",
      requests: [makePageRequest({ name: "closed_issues" })],
    });
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED, {
      // POST /api/chat/pages/{id}/requests/approve
      [`POST ${APPROVE}`]: (init?: RequestInit) =>
        init?.body === JSON.stringify({ approval_hash: "hash-2" })
          ? { ...newList, approved: true }
          : json({ error_code: "CONFLICT", detail: DETAIL }, 409),
      // GET /api/chat/pages/{id}/requests
      [REQUESTS]: newList,
    });
    const requests = within(dialog.getByRole("list", GITHUB_REQUESTS));
    expect(requests.getByText("open_issues")).toBeVisible();
    await pressAllow(dialog);

    await waitFor(() => expect(error).toHaveBeenCalledWith(DETAIL));
    expect(await requests.findByText("closed_issues")).toBeVisible();
    expect(dialog.queryByText("open_issues")).toBeNull();
    expect(done).not.toHaveBeenCalled();

    // The next Allow is for the list that the user sees now, after the user
    // had the time to read it.
    await waitFor(() => expect(dialog.getByRole("button", SKIP)).toBeEnabled());
    expect(dialog.getByRole("button", ALLOW)).toBeDisabled();
    await pressAllow(dialog);
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(
      fetchMock.mock.calls
        .filter(([url]) => url === APPROVE)
        .map(([, init]) => init?.body)
    ).toEqual([
      JSON.stringify({ approval_hash: "hash-1" }),
      JSON.stringify({ approval_hash: "hash-2" }),
    ]);
  });

  test("an Allow that fails with no reason says so and reads the list again", async () => {
    const error = jest.spyOn(toast, "error");
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED, {
      // POST /api/chat/pages/{id}/requests/approve
      [`POST ${APPROVE}`]: () => json(null, 500),
      // GET /api/chat/pages/{id}/requests
      [REQUESTS]: NOT_ALLOWED,
    });
    await pressAllow(dialog);

    await waitFor(() => expect(error).toHaveBeenCalledWith(copy.allowError));
    await waitFor(() =>
      expect(dialog.getByRole("button", ALLOW)).toBeEnabled()
    );
    expect(fetchMock).toHaveBeenCalledWith(REQUESTS);
    expect(done).not.toHaveBeenCalled();
  });

  test("an allowed list has no Allow: the dialog asks only for the connections", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({ requests: [NEEDS_SIGN_IN] }),
      { [MEMBERS]: [GITHUB] }
    );
    expect(dialog.getByText(copy.connect.title)).toBeVisible();
    expect(dialog.queryByText(copy.allow.title)).toBeNull();
    expect(dialog.queryByRole("button", ALLOW)).toBeNull();
    expect(dialog.getByRole("button", SKIP)).toBeEnabled();
    expect(dialog.getByRole("button", CONNECT)).toBeEnabled();
  });

  test("a connect reads the list again and ends the question when nothing is left to connect", async () => {
    const { dialog, done, fetchMock } = await renderModal(
      makePageRequestsReview({
        requests: [makePageRequest({ cause: "no_access" })],
      }),
      connectRoutes(ALLOWED)
    );
    await user().click(dialog.getByRole("button", CONNECT));

    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(
      requestBody(fetchMock, "PUT", "/api/integrations/1/enabled")
    ).toEqual({ enabled: true });
    expect(fetchMock).toHaveBeenCalledWith(REQUESTS);
  });

  test("a connect keeps the question for a list that the user did not allow yet", async () => {
    const { dialog, done } = await renderModal(
      makePageRequestsReview({
        approved: false,
        requests: [makePageRequest({ cause: "no_access" })],
      }),
      connectRoutes(NOT_ALLOWED)
    );
    await user().click(dialog.getByRole("button", CONNECT));

    expect(await dialog.findByText("Connected")).toBeVisible();
    expect(dialog.getByRole("button", ALLOW)).toBeVisible();
    expect(done).not.toHaveBeenCalled();
  });
});
