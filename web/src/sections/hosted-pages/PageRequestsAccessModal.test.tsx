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
import PageRequestsAccessModal from "@/sections/hosted-pages/PageRequestsAccessModal";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const REQUESTS = `/api/chat/pages/${ARTIFACT_ID}/requests`;
const APPROVE = `${REQUESTS}/approve`;
const MEMBERS = "/api/integrations";
const copy = messages.chat.hostedPage.requestsAccess;
const stopped = messages.chat.hostedPage.dataRequest.error.stopped;
const ALLOW = { name: copy.allowButton.label };
const SKIP = { name: copy.skipButton.label };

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

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

describe("PageRequestsAccessModal", () => {
  afterEach(() => jest.restoreAllMocks());

  /** Shows the question of `review` to a user with the apps of
   * GET /api/integrations, once that list is here. */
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

  /** Opens the fold of an app's row and gives its requests. */
  async function openRequests(
    dialog: ReturnType<typeof within>,
    fold: string,
    label: string
  ) {
    await setupUser().click(dialog.getByRole("button", { name: fold }));
    const list = within(await dialog.findByRole("list", { name: label }));
    return list.getAllByRole("listitem");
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

  test("lists each app that the page reads with the count of its requests, and the requests under a fold", async () => {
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
    // The requests stay under the folds until the user opens one.
    expect(dialog.queryByRole("list")).toBeNull();

    const github = await openRequests(
      dialog,
      "2 requests",
      "Data requests of GitHub"
    );
    expect(github).toHaveLength(2);
    expect(github[0]).toHaveTextContent("open_issues");
    expect(github[0]).toHaveTextContent("List issues in GitHub");
    expect(github[0]).toHaveTextContent("onyx");
    expect(github[1]).toHaveTextContent("pull_requests");
    expect(github[1]).toHaveTextContent("List pull requests in GitHub");
    const linear = await openRequests(
      dialog,
      "1 request",
      "Data requests of Linear"
    );
    expect(linear).toHaveLength(1);
    expect(linear[0]).toHaveTextContent("tickets");
    expect(linear[0]).toHaveTextContent("List tickets in Linear");
  });

  test("shows an app's name without the bidi controls that the app put in it", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({
        approved: false,
        requests: [makePageRequest({ app: "Git\u202EHub" })],
      })
    );
    expect(dialog.getByText("GitHub")).toBeVisible();
    await openRequests(dialog, "1 request", "Data requests of GitHub");
    expect(screen.getByRole("dialog").textContent).not.toMatch(
      /[\u202A-\u202E\u2066-\u2069]/
    );
  });

  test("an app that the user can connect has Connect in its row", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({ approved: false, requests: [NEEDS_SIGN_IN] }),
      { [MEMBERS]: [GITHUB] }
    );
    expect(
      dialog.getByRole("button", { name: "Connect GitHub" })
    ).toBeEnabled();
    expect(dialog.getByText("Not connected")).toBeVisible();
  });

  test("an app that is not in the user's list says to ask an admin, with no Connect", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({
        approved: false,
        requests: [makePageRequest({ cause: "no_access" })],
      }),
      { [MEMBERS]: [] }
    );
    expect(dialog.getByText("Ask your admin for access.")).toBeVisible();
    expect(dialog.getByText("Not available")).toBeVisible();
    expect(dialog.queryByRole("button", { name: /^Connect/ })).toBeNull();
  });

  test("an app that the user has connected has no Connect and no reason", async () => {
    const { dialog } = await renderModal(NOT_ALLOWED);
    expect(dialog.getByText("Connected")).toBeVisible();
    expect(dialog.queryByRole("button", { name: /^Connect/ })).toBeNull();
    expect(dialog.queryByText("Ask your admin for access.")).toBeNull();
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
    const [signIn, blocked] = await openRequests(
      dialog,
      "2 requests",
      "Data requests of GitHub"
    );
    expect(signIn).toHaveTextContent("open_issues");
    expect(signIn).not.toHaveTextContent(stopped.notConnected);
    expect(blocked).toHaveTextContent(stopped.policy);
  });

  test("requests whose action is gone show in a row with no app and no state", async () => {
    const { dialog } = await renderModal(
      makePageRequestsReview({
        approved: false,
        requests: [
          makePageRequest({
            integration_id: null,
            app: null,
            action: null,
            cause: "action_unavailable",
          }),
        ],
      })
    );
    expect(dialog.getByText(copy.app.gone)).toBeVisible();
    expect(dialog.queryByText("Not available")).toBeNull();
    expect(dialog.queryByText("Ask your admin for access.")).toBeNull();
    const [gone] = await openRequests(
      dialog,
      "1 request",
      `Data requests of ${copy.app.gone}`
    );
    expect(gone).toHaveTextContent(stopped.actionUnavailable);
  });

  test("Allow saves the user's approval of the list that shows and ends the question", async () => {
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED, {
      // POST /api/chat/pages/{id}/requests/approve
      [`POST ${APPROVE}`]: ALLOWED,
    });
    await setupUser().click(dialog.getByRole("button", ALLOW));

    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(fetchMock).toHaveBeenCalledWith(APPROVE, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ list_hash: "hash-1" }),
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
    await setupUser().click(dialog.getByRole("button", ALLOW));

    // The list is allowed, so the dialog asks only for the connection.
    expect(await dialog.findByText(copy.connect.title)).toBeVisible();
    expect(dialog.queryByRole("button", ALLOW)).toBeNull();
    expect(
      dialog.getByRole("button", { name: "Connect GitHub" })
    ).toBeEnabled();
    await waitFor(() => expect(dialog.getByRole("button", SKIP)).toBeEnabled());
    expect(requestBody(fetchMock, "POST", APPROVE)).toEqual({
      list_hash: "hash-1",
    });
    expect(done).not.toHaveBeenCalled();
  });

  test("Skip ends the question and saves nothing", async () => {
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED);
    await setupUser().click(dialog.getByRole("button", SKIP));
    expect(done).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls).toEqual([[MEMBERS]]);
  });

  test("the close button ends the question and saves nothing", async () => {
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED);
    await setupUser().click(dialog.getByRole("button", { name: "Close" }));
    // The button and the dialog that it closes each end the question.
    expect(done).toHaveBeenCalled();
    expect(fetchMock.mock.calls).toEqual([[MEMBERS]]);
  });

  test("Escape ends the question and saves nothing", async () => {
    const { done, fetchMock } = await renderModal(NOT_ALLOWED);
    await setupUser().keyboard("{Escape}");
    expect(done).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls).toEqual([[MEMBERS]]);
  });

  test("while Allow saves, the user cannot answer a second time or leave", async () => {
    const saved = deferred<PageRequestsReview>();
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED, {
      // POST /api/chat/pages/{id}/requests/approve
      [`POST ${APPROVE}`]: () => saved.promise,
    });
    const user = setupUser();
    await user.click(dialog.getByRole("button", ALLOW));
    expect(dialog.getByRole("button", ALLOW)).toBeDisabled();
    expect(dialog.getByRole("button", SKIP)).toBeDisabled();
    expect(dialog.queryByRole("button", { name: "Close" })).toBeNull();
    await user.keyboard("{Escape}");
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
      list_hash: "hash-2",
      requests: [makePageRequest({ name: "closed_issues" })],
    });
    const { dialog, done, fetchMock } = await renderModal(NOT_ALLOWED, {
      // POST /api/chat/pages/{id}/requests/approve
      [`POST ${APPROVE}`]: (init?: RequestInit) =>
        init?.body === JSON.stringify({ list_hash: "hash-2" })
          ? { ...newList, approved: true }
          : json({ error_code: "CONFLICT", detail: DETAIL }, 409),
      // GET /api/chat/pages/{id}/requests
      [REQUESTS]: newList,
    });
    const requests = "Data requests of GitHub";
    const [reviewed] = await openRequests(dialog, "1 request", requests);
    expect(reviewed).toHaveTextContent("open_issues");
    const user = setupUser();
    await user.click(dialog.getByRole("button", ALLOW));

    await waitFor(() => expect(error).toHaveBeenCalledWith(DETAIL));
    expect(
      await within(dialog.getByRole("list", { name: requests })).findByText(
        "closed_issues"
      )
    ).toBeVisible();
    expect(dialog.queryByText("open_issues")).toBeNull();
    expect(done).not.toHaveBeenCalled();

    // The next Allow is for the list that the user sees now.
    await waitFor(() =>
      expect(dialog.getByRole("button", ALLOW)).toBeEnabled()
    );
    await user.click(dialog.getByRole("button", ALLOW));
    await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
    expect(
      fetchMock.mock.calls
        .filter(([url]) => url === APPROVE)
        .map(([, init]) => init?.body)
    ).toEqual([
      JSON.stringify({ list_hash: "hash-1" }),
      JSON.stringify({ list_hash: "hash-2" }),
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
    await setupUser().click(dialog.getByRole("button", ALLOW));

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
    expect(
      dialog.getByRole("button", { name: "Connect GitHub" })
    ).toBeEnabled();
  });

  test("a connect reads the list again and ends the question when nothing is left to connect", async () => {
    const { dialog, done, fetchMock } = await renderModal(
      makePageRequestsReview({
        requests: [makePageRequest({ cause: "no_access" })],
      }),
      connectRoutes(ALLOWED)
    );
    await setupUser().click(
      dialog.getByRole("button", { name: "Connect GitHub" })
    );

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
    await setupUser().click(
      dialog.getByRole("button", { name: "Connect GitHub" })
    );

    expect(await dialog.findByText("Connected")).toBeVisible();
    expect(dialog.getByRole("button", ALLOW)).toBeEnabled();
    expect(done).not.toHaveBeenCalled();
  });
});
