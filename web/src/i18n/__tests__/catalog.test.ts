/**
 * Guards what the type system cannot see inside the message strings:
 * - every message in every locale parses as ICU,
 * - each translation uses exactly the same ICU placeholders as its English
 *   source,
 * - no plural branch carries text that the locale never shows.
 *
 * Key parity (no missing or extra keys per locale) is a compile-time check —
 * see src/i18n/messages/keyParity.ts.
 */
import {
  parse,
  TYPE,
  type MessageFormatElement,
} from "@formatjs/icu-messageformat-parser";

import ar from "@/i18n/messages/ar.json";
import az from "@/i18n/messages/az.json";
import de from "@/i18n/messages/de.json";
import en from "@/i18n/messages/en.json";
import es from "@/i18n/messages/es.json";
import fr from "@/i18n/messages/fr.json";
import ja from "@/i18n/messages/ja.json";
import ko from "@/i18n/messages/ko.json";
import pt from "@/i18n/messages/pt.json";
import zh from "@/i18n/messages/zh.json";

type MessageTree = { [key: string]: string | MessageTree };

const TARGET_LOCALES: Record<string, MessageTree> = {
  ar,
  az,
  de,
  es,
  fr,
  ja,
  ko,
  pt,
  zh,
};

function flatten(tree: MessageTree, prefix = ""): Record<string, string> {
  const flat: Record<string, string> = {};
  for (const [key, value] of Object.entries(tree)) {
    const path = prefix ? `${prefix}.${key}` : key;
    if (typeof value === "string") {
      flat[path] = value;
    } else {
      Object.assign(flat, flatten(value, path));
    }
  }
  return flat;
}

function collectArguments(
  elements: MessageFormatElement[],
  into: Set<string>
): Set<string> {
  for (const element of elements) {
    switch (element.type) {
      case TYPE.argument:
      case TYPE.number:
      case TYPE.date:
      case TYPE.time:
        into.add(element.value);
        break;
      case TYPE.plural:
      case TYPE.select:
        into.add(element.value);
        for (const option of Object.values(element.options)) {
          collectArguments(option.value, into);
        }
        break;
      case TYPE.tag:
        into.add(element.value);
        collectArguments(element.children, into);
        break;
      default:
        break;
    }
  }
  return into;
}

function sortedArguments(message: string): string[] {
  return Array.from(collectArguments(parse(message), new Set<string>())).sort();
}

// Canonical structure: argument kinds, select branches with exact keys
// and contents, tag names with contents. Siblings compare unordered
// (word order is translation freedom), plural branches merge (CLDR).
function canonicalShape(elements: MessageFormatElement[]): string {
  const parts: string[] = [];
  for (const element of elements) {
    switch (element.type) {
      case TYPE.argument:
        parts.push(`arg:${element.value}`);
        break;
      case TYPE.number:
        parts.push(`number:${element.value}`);
        break;
      case TYPE.date:
        parts.push(`date:${element.value}`);
        break;
      case TYPE.time:
        parts.push(`time:${element.value}`);
        break;
      case TYPE.plural: {
        const union = new Set<string>();
        for (const option of Object.values(element.options)) {
          for (const part of canonicalShape(option.value).split("|")) {
            if (part) union.add(part);
          }
        }
        parts.push(
          `plural:${element.value}{${Array.from(union).sort().join("|")}}`
        );
        break;
      }
      case TYPE.select: {
        const branches = Object.entries(element.options)
          .map(([key, option]) => `${key}{${canonicalShape(option.value)}}`)
          .sort();
        parts.push(`select:${element.value}(${branches.join("|")})`);
        break;
      }
      case TYPE.tag:
        parts.push(`tag:${element.value}{${canonicalShape(element.children)}}`);
        break;
      default:
        break;
    }
  }
  // Multiplicity matters: a repeated argument or tag must repeat in the
  // translation too, so siblings sort without dedup.
  return parts.sort().join("|");
}

const flatEnglish = flatten(en as MessageTree);

// Plural branches that the locale never selects (its CLDR rules have no such
// category) but whose text differs from `other`, so the reader never sees it.
// Use an exact branch such as `=1` for text meant for one specific count.
function unusedPluralBranches(
  elements: MessageFormatElement[],
  categories: ReadonlySet<string>
): string[] {
  const unused: string[] = [];
  for (const element of elements) {
    if (element.type === TYPE.plural) {
      const other = JSON.stringify(element.options.other?.value);
      for (const [key, option] of Object.entries(element.options)) {
        if (
          !key.startsWith("=") &&
          !categories.has(key) &&
          JSON.stringify(option.value) !== other
        ) {
          unused.push(key);
        }
      }
    }
    if (element.type === TYPE.plural || element.type === TYPE.select) {
      for (const option of Object.values(element.options)) {
        unused.push(...unusedPluralBranches(option.value, categories));
      }
    }
    if (element.type === TYPE.tag) {
      unused.push(...unusedPluralBranches(element.children, categories));
    }
  }
  return unused;
}

describe("i18n message catalogs", () => {
  test("every English message is valid ICU", () => {
    for (const [key, message] of Object.entries(flatEnglish)) {
      expect(() => parse(message)).not.toThrow();
      expect(key).not.toBe("");
    }
  });

  for (const [locale, catalog] of Object.entries(TARGET_LOCALES)) {
    test(`${locale}: every message is valid ICU with the same placeholders as English`, () => {
      for (const [key, message] of Object.entries(flatten(catalog))) {
        const englishMessage = flatEnglish[key];
        // Key parity is compile-time checked (messages/keyParity.ts).
        if (englishMessage === undefined) continue;

        expect(() => parse(message)).not.toThrow();
        expect({ key, placeholders: sortedArguments(message) }).toEqual({
          key,
          placeholders: sortedArguments(englishMessage),
        });
        expect({ key, shape: canonicalShape(parse(message)) }).toEqual({
          key,
          shape: canonicalShape(parse(englishMessage)),
        });
      }
    });

    test(`${locale}: each plural branch with its own text is one that the locale selects`, () => {
      const categories = new Set<string>(
        new Intl.PluralRules(locale).resolvedOptions().pluralCategories
      );
      for (const [key, message] of Object.entries(flatten(catalog))) {
        expect({
          key,
          unused: unusedPluralBranches(parse(message), categories),
        }).toEqual({ key, unused: [] });
      }
    });
  }
});
