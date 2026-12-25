import { loadCatalog } from "@/i18n/catalog";
import { SUPPORTED_LOCALES } from "@/i18n/config";

test.each(SUPPORTED_LOCALES)(
  "the server renders %s from its own catalog, without a request",
  async (locale) => {
    // A request would fail the test: `fetch` is not mocked.
    const file: unknown = jest.requireActual(`@/i18n/messages/${locale}.json`);

    expect(await loadCatalog(locale, `/${locale}.json`)).toEqual(file);
  }
);
