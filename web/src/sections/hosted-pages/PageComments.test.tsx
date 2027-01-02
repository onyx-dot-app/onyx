import {
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import type {
  HostedPageCommentView,
  HostedPageRole,
} from "@onyx-ai/shared/api";
import { toast } from "@opal/layouts";
import PageComments from "@/sections/hosted-pages/PageComments";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const COMMENTS = `/api/chat/pages/${ARTIFACT_ID}/comments`;
const pageUrl = (pageNum: number) =>
  `${COMMENTS}?page_num=${pageNum}&page_size=25`;

function comment(
  id: string,
  fields: Partial<HostedPageCommentView> = {}
): HostedPageCommentView {
  return {
    id,
    author_email: "ben@example.com",
    content: `Comment ${id}`,
    created_at: "2020-01-01T10:00:00Z",
    resolved_at: null,
    resolved_by_email: null,
    can_delete: false,
    ...fields,
  };
}

// What `within` gives, with the types of its queries.
type Scope = Omit<typeof screen, "debug" | "logTestingPlaygroundURL">;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

describe("PageComments", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;
  // What the server has, newest first. A write that is not refused changes it.
  let stored: HostedPageCommentView[];
  let refusals: Map<string, Response>;
  const requests = () =>
    fetchMock.mock.calls.map(
      ([url, init]) =>
        `${init?.method ?? "GET"} ${String(url)}${init?.body ? ` ${String(init.body)}` : ""}`
    );
  const writes = () => requests().filter((sent) => !sent.startsWith("GET"));

  beforeEach(() => {
    stored = [];
    refusals = new Map();
    fetchMock = jest
      .spyOn(global, "fetch")
      .mockImplementation(async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        const refusal = refusals.get(`${method} ${url}`);
        if (refusal) return refusal.clone();
        if (method === "GET") {
          const query = new URL(url, "http://x").searchParams;
          const pageNum = Number(query.get("page_num"));
          const open = stored.filter((kept) => kept.resolved_at === null);
          const listed =
            query.get("include_resolved") === "true" ? stored : open;
          return json({
            items: listed.slice(pageNum * 25, pageNum * 25 + 25),
            total_items: listed.length,
            resolved_items: stored.length - open.length,
          });
        }
        if (method === "POST") {
          const added = comment("new", {
            author_email: "me@example.com",
            content: JSON.parse(String(init?.body)).content,
            can_delete: true,
          });
          stored = [added, ...stored];
          return json(added);
        }
        const [id, resolved] = url.slice(COMMENTS.length + 1).split("/");
        stored = stored.flatMap((kept) => {
          if (kept.id !== id) return [kept];
          if (resolved === undefined) return [];
          return [
            method === "PUT"
              ? {
                  ...kept,
                  resolved_at: "2026-12-02T10:00:00Z",
                  resolved_by_email: "me@example.com",
                }
              : { ...kept, resolved_at: null, resolved_by_email: null },
          ];
        });
        return json(null);
      });
  });

  afterEach(() => jest.restoreAllMocks());

  async function open(role: HostedPageRole) {
    const onClose = jest.fn();
    const onRefused = jest.fn();
    render(
      <PageComments
        artifactId={ARTIFACT_ID}
        role={role}
        overlay={false}
        onClose={onClose}
        onRefused={onRefused}
      />
    );
    const panel = within(await screen.findByTestId("page-comments"));
    await waitFor(() => expect(requests()).toContain(`GET ${pageUrl(0)}`));
    return { panel, onClose, onRefused };
  }

  const rows = (panel: Scope) =>
    panel.queryAllByRole("listitem").map((row): Scope => within(row));
  function rowOf(panel: Scope, text: string) {
    const row = rows(panel).find((found) => found.queryByText(text) !== null);
    if (!row) throw new Error(`No comment with the text: ${text}`);
    return row;
  }

  test("a viewer reads the comments in the server's order and changes none", async () => {
    stored = [
      comment("2", {
        author_email: "cara@example.com",
        content: "Yes, finance closed it.",
        resolved_at: "2026-12-02T10:00:00Z",
        resolved_by_email: "ana@example.com",
      }),
      comment("1", { content: "Is the March number final?" }),
    ];
    const { panel } = await open("VIEWER");

    await setupUser().click(
      await panel.findByRole("button", { name: "Show resolved (1)" })
    );
    await panel.findByText("Yes, finance closed it.");
    const [newest, oldest] = rows(panel);
    expect(newest?.getByText("cara@example.com")).toBeVisible();
    expect(newest?.getByText("Yes, finance closed it.")).toBeVisible();
    expect(newest?.getByText("Resolved")).toBeVisible();
    expect(oldest?.getByText("ben@example.com")).toBeVisible();
    expect(oldest?.getByText("Is the March number final?")).toBeVisible();
    expect(oldest?.queryByText("Resolved")).toBeNull();
    // Each comment says when it was written.
    expect(oldest?.getByText(/ago$/)).toBeVisible();

    expect(panel.queryByRole("textbox")).toBeNull();
    expect(panel.queryByRole("button", { name: "Comment" })).toBeNull();
    expect(panel.queryByRole("button", { name: "Resolve" })).toBeNull();
    expect(panel.queryByRole("button", { name: "Reopen" })).toBeNull();
    expect(panel.queryByRole("button", { name: "Delete" })).toBeNull();
    expect(writes()).toEqual([]);
  });

  test.each<HostedPageRole>(["COMMENTER", "EDITOR", "OWNER"])(
    "a %s adds a comment, which shows first",
    async (role) => {
      stored = [comment("1")];
      const { panel } = await open(role);
      await panel.findByText("Comment 1");
      const add = panel.getByRole("button", { name: "Comment" });
      expect(add).toBeDisabled();

      const user = setupUser();
      await user.type(
        panel.getByRole("textbox", { name: "New comment" }),
        "  The chart needs a legend.  "
      );
      await user.click(add);

      expect(await panel.findByText("The chart needs a legend.")).toBeVisible();
      expect(writes()).toEqual([
        `POST ${COMMENTS} {"content":"The chart needs a legend."}`,
      ]);
      expect(
        rows(panel).map((row) => row.queryByText("Comment 1") !== null)
      ).toEqual([false, true]);
      expect(panel.getByRole("textbox", { name: "New comment" })).toHaveValue(
        ""
      );
      expect(panel.getByText("Comments (2)")).toBeVisible();
    }
  );

  test("a commenter resolves a comment and opens it again", async () => {
    stored = [comment("1")];
    const { panel } = await open("COMMENTER");
    const user = setupUser();

    await user.click(await panel.findByRole("button", { name: "Resolve" }));
    await user.click(
      await panel.findByRole("button", { name: "Show resolved (1)" })
    );
    expect(await panel.findByText("Resolved")).toBeVisible();
    expect(writes()).toEqual([`PUT ${COMMENTS}/1/resolved`]);

    await user.click(panel.getByRole("button", { name: "Reopen" }));
    await waitFor(() => expect(panel.queryByText("Resolved")).toBeNull());
    expect(panel.getByRole("button", { name: "Resolve" })).toBeEnabled();
    expect(writes()).toEqual([
      `PUT ${COMMENTS}/1/resolved`,
      `DELETE ${COMMENTS}/1/resolved`,
    ]);
  });

  describe("resolved comments", () => {
    const toggle = (panel: Scope, name: string | RegExp) =>
      panel.findByRole("button", { name });

    beforeEach(() => {
      stored = [
        comment("3"),
        comment("2", {
          resolved_at: "2026-12-02T10:00:00Z",
          resolved_by_email: "ana@example.com",
        }),
        comment("1"),
      ];
    });

    test("the panel shows only the open comments, and counts them", async () => {
      const { panel } = await open("VIEWER");

      expect(await panel.findByText("Comments (2)")).toBeVisible();
      expect(rows(panel)).toHaveLength(2);
      expect(panel.queryByText("Comment 2")).toBeNull();
      expect(panel.queryByText("Resolved")).toBeNull();
      expect(requests()).toEqual([`GET ${pageUrl(0)}`]);
    });

    test("the toggle lists the resolved comments too, and hides them again", async () => {
      const { panel } = await open("COMMENTER");
      const user = setupUser();
      const show = await toggle(panel, "Show resolved (1)");
      expect(show).toHaveAttribute("aria-pressed", "false");

      await user.click(show);
      const resolved = within(
        (await panel.findByText("Comment 2")).closest("[role=listitem]")!
      );
      expect(resolved.getByText("Resolved")).toBeVisible();
      expect(resolved.getByRole("button", { name: "Reopen" })).toBeEnabled();
      expect(rows(panel)).toHaveLength(3);
      // The heading still counts the open comments.
      expect(panel.getByText("Comments (2)")).toBeVisible();
      expect(requests()).toContain(`GET ${pageUrl(0)}&include_resolved=true`);
      const hide = panel.getByRole("button", { name: "Hide resolved" });
      expect(hide).toHaveAttribute("aria-pressed", "true");

      await user.click(hide);
      await waitFor(() => expect(panel.queryByText("Comment 2")).toBeNull());
      expect(await toggle(panel, "Show resolved (1)")).toBeVisible();
      expect(writes()).toEqual([]);
    });

    test("a panel with no resolved comment has no toggle", async () => {
      stored = [comment("1")];
      const { panel } = await open("OWNER");

      await panel.findByText("Comment 1");
      expect(panel.queryByRole("button", { name: /resolved/ })).toBeNull();
    });

    test("a resolve while the resolved ones are hidden takes the comment out", async () => {
      const { panel } = await open("EDITOR");
      const user = setupUser();
      await toggle(panel, "Show resolved (1)");

      await user.click(
        rowOf(panel, "Comment 3").getByRole("button", { name: "Resolve" })
      );

      await waitFor(() => expect(panel.queryByText("Comment 3")).toBeNull());
      expect(await toggle(panel, "Show resolved (2)")).toBeVisible();
      expect(panel.getByText("Comments (1)")).toBeVisible();
      expect(panel.getByText("Comment 1")).toBeVisible();
      expect(writes()).toEqual([`PUT ${COMMENTS}/3/resolved`]);
    });

    test("a page whose comments are all resolved offers them, and does not say it has none", async () => {
      stored = [
        comment("1", {
          resolved_at: "2026-12-02T10:00:00Z",
          resolved_by_email: "ana@example.com",
        }),
      ];
      const { panel } = await open("COMMENTER");

      await setupUser().click(await toggle(panel, "Show resolved (1)"));
      expect(await panel.findByText("Comment 1")).toBeVisible();
      expect(panel.getByText("Comments")).toBeVisible();
      expect(panel.queryByText(/^No comments yet/)).toBeNull();
    });
  });

  test("a commenter deletes only their own comment, after the question", async () => {
    stored = [
      comment("mine", { author_email: "me@example.com", can_delete: true }),
      comment("theirs"),
    ];
    const { panel } = await open("COMMENTER");
    await panel.findByText("Comment mine");
    expect(
      rowOf(panel, "Comment theirs").queryByRole("button", { name: "Delete" })
    ).toBeNull();

    const user = setupUser();
    await user.click(
      rowOf(panel, "Comment mine").getByRole("button", { name: "Delete" })
    );
    const dialog = within(await screen.findByRole("dialog"));
    expect(
      dialog.getByText(
        "The comment is deleted for everyone who can open the artifact."
      )
    ).toBeVisible();
    // No delete goes out before the answer.
    expect(writes()).toEqual([]);
    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writes()).toEqual([]);

    await user.click(
      rowOf(panel, "Comment mine").getByRole("button", { name: "Delete" })
    );
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete",
      })
    );
    await waitFor(() => expect(panel.queryByText("Comment mine")).toBeNull());
    expect(writes()).toEqual([`DELETE ${COMMENTS}/mine`]);
    expect(panel.getByText("Comment theirs")).toBeVisible();
  });

  test("an author who is a viewer now deletes their own comment and resolves none", async () => {
    stored = [
      comment("mine", { author_email: "me@example.com", can_delete: true }),
    ];
    const { panel } = await open("VIEWER");

    expect(await panel.findByRole("button", { name: "Delete" })).toBeEnabled();
    expect(panel.queryByRole("button", { name: "Resolve" })).toBeNull();
    expect(panel.queryByRole("textbox")).toBeNull();
  });

  test("the owner deletes a comment of any user, also one with no author", async () => {
    stored = [
      comment("1", { can_delete: true }),
      comment("2", { author_email: null, can_delete: true }),
    ];
    const { panel } = await open("OWNER");

    expect(await panel.findByText("Deleted user")).toBeVisible();
    expect(panel.getAllByRole("button", { name: "Delete" })).toHaveLength(2);
    expect(panel.getAllByRole("button", { name: "Resolve" })).toHaveLength(2);
    const user = setupUser();
    await user.click(
      rowOf(panel, "Comment 2").getByRole("button", { name: "Delete" })
    );
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete",
      })
    );
    await waitFor(() => expect(panel.queryByText("Comment 2")).toBeNull());
    expect(writes()).toEqual([`DELETE ${COMMENTS}/2`]);
  });

  test("reads the comments in pages, and an added comment shows on the first", async () => {
    stored = Array.from({ length: 30 }, (_, index) =>
      comment(String(30 - index))
    );
    const { panel } = await open("COMMENTER");
    expect(await panel.findByText("Comment 30")).toBeVisible();
    expect(rows(panel)).toHaveLength(25);
    expect(panel.getByText("Comments (30)")).toBeVisible();
    expect(panel.queryByText("Comment 5")).toBeNull();

    const user = setupUser();
    await user.click(panel.getByRole("button", { name: /next/i }));
    expect(await panel.findByText("Comment 5")).toBeVisible();
    expect(rows(panel)).toHaveLength(5);
    expect(requests()).toContain(`GET ${pageUrl(1)}`);

    await user.type(panel.getByRole("textbox"), "On the second page");
    await user.click(panel.getByRole("button", { name: "Comment" }));
    expect(await panel.findByText("On the second page")).toBeVisible();
    expect(panel.getByText("Comment 30")).toBeVisible();
    expect(panel.queryByText("Comment 5")).toBeNull();
  });

  test("a page of the list that a delete emptied goes back to the first", async () => {
    stored = Array.from({ length: 26 }, (_, index) =>
      comment(String(26 - index), { can_delete: true })
    );
    const { panel } = await open("OWNER");
    await panel.findByText("Comment 26");
    const user = setupUser();
    await user.click(panel.getByRole("button", { name: /next/i }));
    await panel.findByText("Comment 1");

    await user.click(panel.getByRole("button", { name: "Delete" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete",
      })
    );

    expect(await panel.findByText("Comment 26")).toBeVisible();
    expect(rows(panel)).toHaveLength(25);
  });

  test("shows a comment's text as plain text, with no markdown and no HTML", async () => {
    const text =
      '**bold** [link](https://evil.example) <img src=x onerror="alert(1)"> <b>b</b>\nsecond line';
    stored = [comment("1", { content: text })];
    const { panel } = await open("VIEWER");

    const [row] = await waitFor(() => {
      const found = screen.getAllByRole("listitem");
      expect(found).toHaveLength(1);
      return found;
    });
    expect(row).toHaveTextContent("**bold** [link](https://evil.example)");
    expect(row?.textContent).toContain(text);
    expect(row?.querySelector("strong, b, a, img, em, code")).toBeNull();
    expect(panel.queryByRole("link")).toBeNull();
  });

  test("shows a comment without the characters that reorder the text around it", async () => {
    stored = [
      comment("1", {
        author_email: "ben\u202e@example.com",
        content: "safe\u202egnp.exe",
      }),
    ];
    const { panel } = await open("VIEWER");

    expect(await panel.findByText("safegnp.exe")).toBeVisible();
    expect(panel.getByText("ben@example.com")).toBeVisible();
  });

  test.each<[HostedPageRole, string]>([
    ["VIEWER", "No comments yet."],
    ["COMMENTER", "No comments yet. Add the first one."],
  ])("a page with no comments says so to a %s", async (role, text) => {
    const { panel } = await open(role);
    expect(await panel.findByText(text)).toBeVisible();
    expect(panel.getByText("Comments")).toBeVisible();
    expect(panel.queryByRole("list")).toBeNull();
  });

  test("says why when the comments cannot be read, and reads them again on request", async () => {
    refusals.set(
      `GET ${pageUrl(0)}`,
      json({ detail: "Artifact not found" }, 404)
    );
    const { panel } = await open("COMMENTER");
    expect(await panel.findByText("Artifact not found")).toBeVisible();

    stored = [comment("1")];
    refusals.clear();
    await setupUser().click(panel.getByRole("button", { name: "Try again" }));
    expect(await panel.findByText("Comment 1")).toBeVisible();
    expect(panel.queryByText("Artifact not found")).toBeNull();
  });

  test("a later page that cannot be read says so, and shows no comments of the page before", async () => {
    stored = Array.from({ length: 30 }, (_, index) =>
      comment(String(30 - index))
    );
    const { panel } = await open("VIEWER");
    await panel.findByText("Comment 30");
    refusals.set(
      `GET ${pageUrl(1)}`,
      json({ detail: "Artifact not found" }, 404)
    );

    const user = setupUser();
    await user.click(panel.getByRole("button", { name: /next/i }));
    expect(await panel.findByText("Artifact not found")).toBeVisible();
    expect(panel.queryByText("Comment 30")).toBeNull();
    expect(rows(panel)).toHaveLength(0);

    refusals.clear();
    await user.click(panel.getByRole("button", { name: "Try again" }));
    expect(await panel.findByText("Comment 5")).toBeVisible();
    expect(panel.queryByText("Artifact not found")).toBeNull();
  });

  test("a long comment is cut until the reader asks for the rest", async () => {
    stored = [
      comment("long", { content: Array(1000).fill("line").join("\n") }),
      comment("short"),
    ];
    // jsdom has no layout: the cut text is the one that is taller than its box.
    jest
      .spyOn(HTMLElement.prototype, "scrollHeight", "get")
      .mockImplementation(function (this: HTMLElement) {
        return this.textContent?.startsWith("line") ? 5000 : 0;
      });
    const { panel } = await open("VIEWER");
    const long = rowOf(panel, "Comment short") && rows(panel)[0];
    if (!long) throw new Error("No first comment");

    const more = await long.findByRole("button", { name: "Show more" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    // A comment that fits offers nothing.
    expect(
      rowOf(panel, "Comment short").queryByRole("button", { name: "Show more" })
    ).toBeNull();
    const body = long.getByText(/^line/);
    expect(body).toHaveClass("overflow-hidden");
    expect(body.style.getPropertyValue("-webkit-line-clamp")).toBe("8");

    await setupUser().click(more);
    expect(body).not.toHaveClass("overflow-hidden");
    await setupUser().click(long.getByRole("button", { name: "Show less" }));
    expect(body).toHaveClass("overflow-hidden");
  });

  test("a read that fails with no reason gets the panel's own words", async () => {
    refusals.set(`GET ${pageUrl(0)}`, json({ detail: "" }, 500));
    const { panel } = await open("VIEWER");
    expect(
      await panel.findByText("Could not load the comments.")
    ).toBeVisible();
  });

  test("an add that the server refuses says why and keeps the text", async () => {
    const error = jest.spyOn(toast, "error");
    refusals.set(
      `POST ${COMMENTS}`,
      json(
        {
          detail:
            "A page can have at most 5000 comments. Delete a comment to add one.",
        },
        409
      )
    );
    const { panel } = await open("COMMENTER");
    const user = setupUser();
    await user.type(panel.getByRole("textbox"), "One more");
    await user.click(panel.getByRole("button", { name: "Comment" }));

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "A page can have at most 5000 comments. Delete a comment to add one."
      )
    );
    expect(panel.getByRole("textbox")).toHaveValue("One more");
    await waitFor(() =>
      expect(panel.getByRole("button", { name: "Comment" })).toBeEnabled()
    );
  });

  test("an add that fails with no reason gets the panel's own words", async () => {
    const error = jest.spyOn(toast, "error");
    refusals.set(`POST ${COMMENTS}`, json({ detail: "" }, 500));
    const { panel } = await open("OWNER");
    const user = setupUser();
    await user.type(panel.getByRole("textbox"), "One more");
    await user.click(panel.getByRole("button", { name: "Comment" }));

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "Could not add the comment. Try again."
      )
    );
  });

  test("a resolve that the server refuses says why and keeps the comment open", async () => {
    const error = jest.spyOn(toast, "error");
    stored = [comment("1")];
    refusals.set(
      `PUT ${COMMENTS}/1/resolved`,
      json(
        {
          detail:
            "A viewer of an artifact cannot write or resolve its comments.",
        },
        403
      )
    );
    const { panel, onRefused } = await open("COMMENTER");
    await setupUser().click(
      await panel.findByRole("button", { name: "Resolve" })
    );

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "A viewer of an artifact cannot write or resolve its comments."
      )
    );
    // The role that the page view has is out of date.
    expect(onRefused).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(panel.getByRole("button", { name: "Resolve" })).toBeEnabled()
    );
    expect(panel.queryByText("Resolved")).toBeNull();
  });

  test("a delete that fails says so and keeps the comment", async () => {
    const error = jest.spyOn(toast, "error");
    stored = [comment("1", { can_delete: true })];
    refusals.set(`DELETE ${COMMENTS}/1`, json({ detail: "" }, 500));
    const { panel, onRefused } = await open("OWNER");
    const user = setupUser();
    await user.click(await panel.findByRole("button", { name: "Delete" }));
    await user.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Delete",
      })
    );

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "Could not delete the comment. Try again."
      )
    );
    expect(panel.getByText("Comment 1")).toBeVisible();
    // Only a refusal for the role reads the page again.
    expect(onRefused).not.toHaveBeenCalled();
  });

  test("a comment's text stops at the server's limit", async () => {
    const { panel } = await open("COMMENTER");
    expect(panel.getByRole("textbox")).toHaveAttribute("maxlength", "2000");
  });

  test("Close asks the page to close the panel", async () => {
    const { panel, onClose } = await open("VIEWER");
    await setupUser().click(
      panel.getByRole("button", { name: "Close comments" })
    );
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
