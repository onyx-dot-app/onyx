import { NextIntlClientProvider } from "next-intl";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import ApprovalCard, {
  type ApprovalCardProps,
} from "@/sections/approvals/ApprovalCard";
import PayloadView from "@/sections/approvals/PayloadView";
import messages from "@/i18n/messages/en.json";

const copy = messages.common.approvalCard;

// The props of a card with the approval decisions.
type DecisionCardProps = Extract<ApprovalCardProps, { onDecide: unknown }>;

function renderCard(props: Partial<DecisionCardProps> = {}) {
  const onDecide = jest.fn(async () => {});
  const view = render(
    <ApprovalCard
      actions={[
        { id: "send", name: "Send message", description: "Posts a message" },
      ]}
      appName="Slack"
      body={<PayloadView payload={{ channel: "#general" }} />}
      expiresAt="2099-01-01T00:00:00Z"
      onDecide={onDecide}
      {...props}
    />
  );
  return { ...view, onDecide };
}

afterEach(() => jest.restoreAllMocks());

const title = "Onyx wants to run Send message in Slack";
const deadline = /^Approve by \d{1,2}:\d{2}\s?[AP]M$/;

/** The card's live region. The header's loader, shown while a decision is
 *  sent, is also a status, but it has the name "Loading". */
function announcement(): HTMLElement {
  return screen.getByRole("status", { name: "" });
}

/** The header's fold button, named after the card's title. */
function foldButton(name: string | RegExp = title): HTMLElement {
  return screen.getByRole("button", {
    name:
      typeof name === "string" ? new RegExp(`^(Expand|Fold) ${name}$`) : name,
  });
}

describe("pending", () => {
  it("starts open, with the title and the deadline in the header", () => {
    renderCard();

    expect(foldButton()).toHaveAttribute("aria-expanded", "true");
    const heading = screen.getByText(title);
    expect(heading).toBeVisible();
    // The deadline ends the header row, without seconds, before the fold
    // button.
    const time = screen.getByText(deadline);
    expect(time).toBeVisible();
    expect(
      heading.compareDocumentPosition(time) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(
      time.compareDocumentPosition(foldButton()) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(screen.getByText("#general")).toBeVisible();
    expect(
      screen.getByRole("button", { name: copy.approveOnce.button })
    ).toBeVisible();
  });

  it("shows the details between the header and the decisions", () => {
    renderCard();

    expect(foldButton()).toHaveAttribute("aria-expanded", "true");
    // A single action is named only in the header.
    expect(screen.queryByText("Send message")).not.toBeInTheDocument();
    expect(screen.getAllByText("Posts a message")).toHaveLength(1);
    expect(screen.getAllByText("channel")).toHaveLength(1);
    expect(screen.getAllByText("#general")).toHaveLength(1);

    const value = screen.getByText("#general");
    const approve = screen.getByRole("button", {
      name: copy.approveOnce.button,
    });
    expect(
      screen.getByText(title).compareDocumentPosition(value) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(
      value.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it("shows the subtitle as the first line of the details", () => {
    renderCard({ subtitle: "Confirm\u202E the channel." });

    const subtitle = screen.getByText("Confirm the channel.");
    expect(subtitle).toBeVisible();
    expect(
      subtitle.compareDocumentPosition(screen.getByText("Posts a message")) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it("puts Reject first and the broader approval last, as the primary decision", () => {
    const { unmount } = renderCard({ sessionScope: "chat" });
    const decisions = () =>
      screen
        .getAllByRole("button")
        .filter((button) => !button.hasAttribute("aria-expanded"))
        .map((button) => [
          button.textContent,
          button.getAttribute("data-interactive-variant"),
          button.getAttribute("data-interactive-prominence"),
        ]);
    expect(decisions()).toEqual([
      [copy.reject.button, "danger", "secondary"],
      [copy.approveOnce.button, "default", "secondary"],
      [copy.approveChat.button, "default", "primary"],
    ]);
    unmount();

    // With no broader approval, approving once is the primary decision.
    renderCard({ canApproveForSession: false });
    expect(decisions()).toEqual([
      [copy.reject.button, "danger", "secondary"],
      [copy.approveOnce.button, "default", "primary"],
    ]);
  });

  it("takes the announcement with its deadline from one message", () => {
    // A translator may reorder the headline and deadline.
    const reordered = {
      ...messages,
      common: {
        ...messages.common,
        approvalCard: {
          ...copy,
          header: { ...copy.header, requiredBy: "By {time}: {headline}" },
        },
      },
    };
    render(
      <NextIntlClientProvider timeZone="UTC" locale="en" messages={reordered}>
        <ApprovalCard
          actions={[{ id: "send", name: "Send message" }]}
          body={null}
          expiresAt="2099-01-01T00:00:00Z"
          onDecide={async () => {}}
        />
      </NextIntlClientProvider>
    );

    expect(announcement()).toHaveTextContent(
      /^By \d{1,2}:\d{2}\s?[AP]M: Send message$/
    );
  });

  it("reports each decision", async () => {
    const user = setupUser();
    const { onDecide } = renderCard();

    await user.click(
      screen.getByRole("button", { name: copy.approveOnce.button })
    );
    await user.click(
      screen.getByRole("button", { name: copy.approveSession.button })
    );
    await user.click(
      screen.getByRole("button", { name: copy.reject.ariaLabel })
    );
    expect(onDecide.mock.calls).toEqual([
      ["approve_once"],
      ["approve_session"],
      ["reject"],
    ]);
  });

  it("names who asks in its one title line", () => {
    const { rerender, onDecide } = renderCard();
    expect(
      screen.getByText("Onyx wants to run Send message in Slack")
    ).toBeVisible();

    rerender(
      <ApprovalCard
        actions={[{ id: "send", name: "Send message" }]}
        appName="Slack"
        requester="Researcher"
        body={null}
        onDecide={onDecide}
      />
    );
    expect(
      screen.getByText("Researcher wants to run Send message in Slack")
    ).toBeVisible();
    expect(screen.queryByText(/Onyx/)).not.toBeInTheDocument();
  });

  it("names a single action alone when there is no app", () => {
    renderCard({ appName: undefined });
    expect(screen.getByText("Onyx wants to run Send message")).toBeVisible();
    expect(announcement()).toHaveTextContent(
      /^Approval requested: Send message\. Approve by/
    );
  });

  it("counts several actions and lists them in the details", () => {
    renderCard({
      actions: [
        { id: "send", name: "Send message", description: "Posts a message" },
        { id: "delete", name: "Delete message" },
      ],
    });
    expect(announcement()).toHaveTextContent(
      /^Approval requested: 2 actions in Slack\. Approve by/
    );

    expect(screen.getByText("Send message: Posts a message")).toBeVisible();
    expect(screen.getByText("Delete message")).toBeVisible();
  });

  it("labels the session approval for a chat and hides it when not allowed", () => {
    const { rerender, onDecide } = renderCard({ sessionScope: "chat" });
    expect(screen.getByText(copy.approveChat.button)).toBeInTheDocument();

    rerender(
      <ApprovalCard
        actions={[{ id: "send", name: "Send message" }]}
        body={null}
        canApproveForSession={false}
        onDecide={onDecide}
      />
    );
    expect(screen.queryByText(copy.approveChat.button)).not.toBeInTheDocument();
    expect(
      screen.queryByText(copy.approveSession.button)
    ).not.toBeInTheDocument();
  });

  it("wraps long action text and keeps the title on one line", () => {
    const description = `Calls ${"/very/long/path".repeat(20)}`;
    const { unmount } = renderCard({
      actions: [{ id: "send", name: "Send message", description }],
    });
    // The title stays on one line, as a tool card's does; a cut one shows in
    // a tooltip.
    expect(screen.getByText(title)).toHaveClass("truncate");
    expect(screen.getByText(description)).not.toHaveClass("truncate");
    unmount();

    renderCard({
      actions: [
        { id: "send", name: "Send message", description },
        { id: "delete", name: "Delete message" },
      ],
    });
    expect(screen.getByText(`Send message: ${description}`)).not.toHaveClass(
      "truncate"
    );
  });

  it("shows the headline and payload without bidi controls", () => {
    // U+202E reverses the text after it, so "fdp.sbeR" would read "Rebs.pdf"
    const { container } = renderCard({
      actions: [{ id: "delete", name: "Delete \u202Efdp.sbeR" }],
      appName: undefined,
      body: (
        <PayloadView
          payload={{
            "Delete\u202E": ["\u202Efdp.sbeR (1 version)"],
            nested: { name: "\u202Ex" },
          }}
        />
      ),
    });

    expect(screen.getByText("Onyx wants to run Delete fdp.sbeR")).toBeVisible();
    expect(screen.getByText("fdp.sbeR (1 version)")).toBeVisible();
    expect(container.textContent).not.toContain("\u202E");
  });

  it("disables the decisions while one is submitted", async () => {
    const user = setupUser();
    renderCard({ onDecide: () => new Promise<void>(() => {}) });
    await user.click(
      screen.getByRole("button", { name: copy.approveOnce.button })
    );
    for (const name of [
      copy.approveOnce.button,
      copy.approveSession.button,
      copy.reject.ariaLabel,
    ]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
  });

  it("shows no spinner while it waits for a person, only while it sends", async () => {
    const user = setupUser();
    renderCard({ onDecide: () => new Promise<void>(() => {}) });
    expect(screen.queryByRole("status", { name: "Loading" })).toBeNull();

    await user.click(
      screen.getByRole("button", { name: copy.approveOnce.button })
    );
    expect(screen.getByRole("status", { name: "Loading" })).toBeInTheDocument();
  });

  it("names each decision with a name that holds its visible text", () => {
    renderCard();
    for (const label of [
      copy.approveOnce.button,
      copy.approveSession.button,
      copy.reject.button,
    ]) {
      const button = screen
        .getAllByRole("button")
        .find((node) => node.textContent === label);
      expect(button).toBeDefined();
      expect(button).toHaveAccessibleName(expect.stringContaining(label));
    }
  });

  it("folds and opens the details but keeps the decisions", async () => {
    const user = setupUser();
    renderCard();

    await user.click(foldButton());
    expect(foldButton()).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("#general")).not.toBeInTheDocument();

    await user.click(foldButton());
    expect(foldButton()).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("#general")).toBeVisible();
    expect(
      screen.getByRole("button", { name: copy.approveOnce.button })
    ).toBeVisible();
  });

  it("opens the details to show a failed decision", async () => {
    jest.spyOn(console, "error").mockImplementation(() => {});
    const user = setupUser();
    renderCard({ onDecide: () => Promise.reject(new Error("offline")) });
    await user.click(foldButton());
    expect(foldButton()).toHaveAttribute("aria-expanded", "false");

    await user.click(
      screen.getByRole("button", { name: copy.reject.ariaLabel })
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      copy.submitError
    );
    expect(foldButton()).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByRole("button", { name: copy.reject.ariaLabel })
    ).toBeEnabled();
  });

  it("announces the wait in a live region", () => {
    renderCard();
    expect(announcement()).toHaveTextContent(
      "Approval requested: Send message in Slack"
    );
  });

  it("folds every card, a short one too", () => {
    render(
      <ApprovalCard
        actions={[{ id: "send", name: "Send message" }]}
        subtitle="Confirm the channel."
        body={<PayloadView payload={{ channel: "#general" }} />}
        onDecide={async () => {}}
      />
    );
    expect(screen.getByText("Confirm the channel.")).toBeVisible();
    expect(screen.getByText("#general")).toBeVisible();
    expect(screen.getByRole("button", { name: /^Fold / })).toBeInTheDocument();
  });

  it("shows a request's own buttons and announcement in place of the decisions", () => {
    render(
      <ApprovalCard
        actions={[{ id: "1", name: "Slack" }]}
        title="Onyx wants to connect Slack"
        announcement="Onyx wants to connect Slack"
        body={null}
        decisions={<button type="button">Not now</button>}
      />
    );
    expect(announcement()).toHaveTextContent("Onyx wants to connect Slack");
    expect(screen.getByRole("button", { name: "Not now" })).toBeVisible();
    expect(
      screen.queryByRole("button", { name: copy.reject.ariaLabel })
    ).not.toBeInTheDocument();
  });

  it("shows no decisions when a request's own buttons are empty", () => {
    render(
      <ApprovalCard
        actions={[{ id: "1", name: "Slack" }]}
        body={null}
        decisions={null}
      />
    );
    // Only the header's fold button is left.
    expect(screen.getByRole("button")).toHaveAccessibleName(/^Fold /);
  });
});
