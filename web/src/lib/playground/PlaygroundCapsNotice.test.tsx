import { render, screen } from "@tests/setup/test-utils";
import PlaygroundCapsNotice from "@/lib/playground/PlaygroundCapsNotice";

// The notice renders as Opal markdown. Under Jest, react-markdown's default
// export loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));

describe("playground caps notice", () => {
  test("shows what is used of the connector cap, with the sales link", () => {
    render(
      <PlaygroundCapsNotice caps={{ connectors: { used: 2, limit: 5 } }} />
    );
    expect(screen.getByText("Playground Limits")).toBeInTheDocument();
    // The markdown source, since react-markdown is stubbed above.
    expect(
      screen.getByText(
        /2 of 5 connectors.*\[Talk to sales\]\(https:\/\/www\.onyx\.app\/contact-sales\)/
      )
    ).toBeInTheDocument();
  });

  test("says when the cap is reached", () => {
    render(
      <PlaygroundCapsNotice caps={{ connectors: { used: 5, limit: 5 } }} />
    );
    expect(
      screen.getByText(/reached the playground's limit of 5 connectors/)
    ).toBeInTheDocument();
  });

  test("renders nothing off the playground", () => {
    const { container } = render(<PlaygroundCapsNotice caps={{}} />);
    expect(container).toBeEmptyDOMElement();
  });
});
