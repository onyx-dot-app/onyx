import { stripBidiControls } from "@onyx-ai/shared/utils";

describe("stripBidiControls", () => {
  it("removes embedding, override, isolate and mark controls", () => {
    // U+202E reverses the text after it, so "fdp.sbeR" would read "Rebs.pdf".
    expect(
      stripBidiControls(
        "\u202Afdp\u202B.\u202C\u202D\u202Esbe\u2066R\u2067\u2068\u2069\u200E\u200F\u061C"
      )
    ).toBe("fdp.sbeR");
  });

  it("keeps all other text as it is", () => {
    const text = "Résumé: 報告 שלום\n\tdone";
    expect(stripBidiControls(text)).toBe(text);
  });
});
