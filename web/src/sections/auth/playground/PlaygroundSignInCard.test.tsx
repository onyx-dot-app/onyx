/**
 * @jest-environment jsdom
 */
import { render, screen } from "@tests/setup/test-utils";
import PlaygroundSignInCard from "@/sections/auth/playground/PlaygroundSignInCard";
import PlaygroundSignInForm from "@/sections/auth/playground/PlaygroundSignInForm";

// The card renders Opal markdown. Under Jest, react-markdown's default
// export loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));

describe("playground sign-in card", () => {
  test("shows the email link, the terms, the facts and the long-term links", () => {
    render(
      <PlaygroundSignInCard>
        <PlaygroundSignInForm authUrl={null} nextUrl={null} />
      </PlaygroundSignInCard>
    );

    expect(
      screen.getByRole("heading", { name: "Onyx Playground" })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Get a link by email" })
    ).toBeInTheDocument();
    expect(screen.getByText(/you agree to the/)).toBeInTheDocument();
    expect(
      screen.getByText("Cited answers from your company's data")
    ).toBeInTheDocument();
    // The panel and the narrow-screen block each list the long-term links.
    expect(
      screen.getAllByRole("link", { name: /Host it yourself/ })
    ).toHaveLength(2);
  });
});
