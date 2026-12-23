import { createTranslator } from "next-intl";
import de from "@/i18n/messages/de.json";
import en from "@/i18n/messages/en.json";
import ko from "@/i18n/messages/ko.json";

// Each language words "for you" and "by you" itself; a translated "you" in
// the name slot gave "von Sie" in German.
describe("Library messages that name a person", () => {
  const cases = [
    ["en", en, "for you", "By you", "for Ana"],
    ["de", de, "für Sie", "Von Ihnen", "für Ana"],
    ["ko", ko, "회원님을 위해", "회원님", "Ana님을 위해"],
  ] as const;

  it.each(cases)(
    "%s words the viewer and others",
    (locale, messages, forYou, byYou, forAna) => {
      const t = createTranslator({
        locale,
        messages,
        namespace: "library.file",
      });
      expect(t("versions.onyxFor", { name: "Ana", who: "you" })).toContain(
        forYou
      );
      expect(t("versions.onyxFor", { name: "Ana", who: "other" })).toContain(
        forAna
      );
      expect(
        t("meta.person", { author: "Ana", who: "you", date: "d" })
      ).toContain(byYou);
      expect(
        t("meta.person", { author: "Ana", who: "other", date: "d" })
      ).toContain("Ana");
    }
  );
});
