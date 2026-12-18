/** The shape of a source's credential spec. The specs live in `@/lib/credentials/constants`. */
import type en from "@/i18n/messages/en.json";
import type { FileTypeCategory } from "@/lib/connectors/types/fileTypes";

type CredentialMessages = (typeof en)["admin"]["credentials"];

/** A field title in `admin.credentials.displayNames`. May use `{source}`. */
export type CredentialDisplayName = keyof CredentialMessages["displayNames"];

/** A field hint in `admin.credentials.hints`. */
export type CredentialHintKey = keyof CredentialMessages["hints"];

/** A select option label in `admin.credentials.options`. */
export type CredentialOptionLabel = keyof CredentialMessages["options"];

/** An auth-method tab label in `admin.credentials.methods.labels`. */
export type CredentialMethodLabel =
  keyof CredentialMessages["methods"]["labels"];

/** An auth-method description in `admin.credentials.methods.descriptions`. */
export type CredentialMethodDescription =
  keyof CredentialMessages["methods"]["descriptions"];

export interface CredentialHint {
  key: CredentialHintKey;
  values?: Record<string, string>;
}

export interface CredentialFieldOptions {
  /** The backend accepts the credential without this field. */
  optional?: boolean;
  hint?: CredentialHint;
  /**
   * Where the account works: its site, host or subdomain. Checks need it
   * before anything else, so the add-connector page asks for it first, above
   * the account, under the same key. It is a form-only field there: it stays
   * in the credential and never goes into the connector config.
   */
  realm?: boolean;
  /** For an optional field: what the backend uses when it is left blank. */
  defaultValue?: string;
  /**
   * For a subdomain realm: the host after it, e.g. `.zendesk.com`, so a
   * pasted host compares equal to the subdomain.
   */
  realmHostSuffix?: string;
}

interface CredentialFieldBase extends CredentialFieldOptions {
  displayName: CredentialDisplayName;
}

/**
 * A string field. `jsonFile` is a JSON key file (a Google service-account
 * key): uploaded or pasted, the field holds its text, which the account
 * stores as it is. `textArea` is text of many lines, such as a PEM
 * certificate.
 */
export type CredentialTextKind =
  | "text"
  | "email"
  | "url"
  | "secret"
  | "jsonFile"
  | "textArea";

/** One choice of a `select` field. `value` is what the backend reads. */
export interface CredentialSelectOption {
  value: string;
  label: CredentialOptionLabel;
}

/** One field of a credential spec. `kind` picks how it renders. */
export type CredentialSpecField =
  | (CredentialFieldBase & { kind: CredentialTextKind })
  | (CredentialFieldBase & { kind: "toggle" | "checkbox" })
  | (CredentialFieldBase & {
      kind: "select";
      options: readonly CredentialSelectOption[];
    })
  | (CredentialFieldBase & { kind: "file"; fileType: FileTypeCategory });

export type CredentialSpecFields = Record<string, CredentialSpecField>;

/** One way to authenticate. It names the spec fields it asks for. */
export interface CredentialSpecMethod<TKey extends string = string> {
  /** The `authentication_method` the backend reads. */
  value: string;
  label: CredentialMethodLabel;
  description?: CredentialMethodDescription;
  /**
   * Shows the description above the fields too, for a method the admin must
   * know about before filling it in. A method with no fields always shows it.
   */
  showDescription?: boolean;
  fields: readonly TKey[];
  /** Hides the "Auto Sync Permissions" access type for this method. */
  disablePermSync?: boolean;
  /**
   * The method sets the account up on its own (an OAuth sign-in that saves
   * it), so the form saves no typed account for it. It names no fields.
   */
  ownSetup?: boolean;
}

/**
 * Fields that replace a spec's own on the add-connector page while the
 * connector form holds every value in `when`, e.g. Confluence Data Center
 * signs in with a personal access token alone.
 */
export interface CredentialFormVariant {
  when: Readonly<Record<string, string | boolean>>;
  fields: CredentialSpecFields;
}

/** A source's credential: its fields and, optionally, its auth methods. */
export interface CredentialSpec {
  /** The name field titles use for `{source}`, like "Microsoft Teams". */
  brandName: string;
  /** Every field, declared once. Keys are what the backend reads. */
  fields: CredentialSpecFields;
  /** Two or more ways to authenticate. The first is the default. */
  methods?: readonly CredentialSpecMethod[];
  /** Field sets for some connector form values. The first match wins. */
  formVariants?: readonly CredentialFormVariant[];
}

export type MethodsOf<TFields> = readonly CredentialSpecMethod<
  Extract<keyof TFields, string>
>[];

/** A spec that keeps its literal field keys and whether it has methods. */
export interface DefinedCredentialSpec<
  TFields extends CredentialSpecFields,
  TMethods extends MethodsOf<TFields> | undefined,
> {
  brandName: string;
  fields: TFields;
  methods: TMethods;
  formVariants?: readonly CredentialFormVariant[];
}

// A file field is uploaded on its own; the stored JSON holds its content as a
// string.
type FieldValueOf<TField> = TField extends { kind: "toggle" | "checkbox" }
  ? boolean
  : string;

type RequiredKeys<TFields> = {
  [K in keyof TFields]: TFields[K] extends { optional: true } ? never : K;
}[keyof TFields];

/**
 * The `credential_json` a spec produces. With auth methods, each field is
 * present only under its own method, so every field is optional.
 */
export type CredentialJsonOf<TSpec> = TSpec extends {
  fields: infer TFields;
}
  ? TSpec extends { methods: readonly unknown[] }
    ? { authentication_method?: string } & {
        [K in keyof TFields]?: FieldValueOf<TFields[K]>;
      }
    : { [K in RequiredKeys<TFields>]: FieldValueOf<TFields[K]> } & {
        [K in Exclude<keyof TFields, RequiredKeys<TFields>>]?: FieldValueOf<
          TFields[K]
        > | null;
      }
  : never;
