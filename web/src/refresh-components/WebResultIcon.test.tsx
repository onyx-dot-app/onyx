import { fireEvent, render } from "@tests/setup/test-utils";
import { ValidSources } from "@/lib/connectors/types/source";
import type { OnyxDocument } from "@/lib/search/types";
import {
  documentIcon,
  WebResultIcon,
} from "@/refresh-components/WebResultIcon";

const faviconOf = (container: HTMLElement) =>
  container.querySelector<HTMLImageElement>("img");

test("a public site's favicon loads without a referrer; a private host is never looked up", () => {
  const publicSite = render(<WebResultIcon url="https://example.com/page" />);
  const favicon = faviconOf(publicSite.container);
  expect(favicon?.src).toContain(encodeURIComponent("https://example.com"));
  expect(favicon).toHaveAttribute("referrerpolicy", "no-referrer");
  expect(favicon).toHaveAttribute("alt", "");

  for (const url of [
    "http://wiki.corp/page",
    "http://10.0.0.5/report",
    "http://intranet/home",
    "not a url",
  ])
    expect(faviconOf(render(<WebResultIcon url={url} />).container)).toBeNull();
});

test("a favicon that fails to load gives way to the globe for its host only", () => {
  const view = render(<WebResultIcon url="https://broken.example/page" />);
  fireEvent.error(faviconOf(view.container)!);
  expect(faviconOf(view.container)).toBeNull();

  view.rerender(<WebResultIcon url="https://example.org/page" />);
  expect(faviconOf(view.container)).not.toBeNull();
});

test("only onyx.app and its subdomains get the Onyx logo", () => {
  expect(
    faviconOf(render(<WebResultIcon url="https://docs.onyx.app/a" />).container)
  ).toBeNull();
  expect(
    faviconOf(
      render(<WebResultIcon url="https://onyx.app.example.com/a" />).container
    )
  ).not.toBeNull();
});

test("a web result's row icon takes the row's icon class", () => {
  const page: OnyxDocument = {
    document_id: "web-1",
    semantic_identifier: "Example",
    link: "https://example.net/page",
    source_type: ValidSources.Web,
    blurb: "",
    boost: 0,
    hidden: false,
    score: 1,
    chunk_ind: 0,
    match_highlights: [],
    metadata: {},
    updated_at: null,
    is_internet: true,
  };
  const Icon = documentIcon(page);
  const { container } = render(<Icon size={16} className="row-glyph" />);
  expect(faviconOf(container)).toHaveClass("row-glyph");
});
