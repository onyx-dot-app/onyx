import { FetchError } from "@/lib/fetcher";
import { importOpenApiSpec, introspectGraphQL } from "@/lib/integrations/svc";
import type {
  GraphQLConfig,
  OpenApiConfigView,
} from "@/lib/integrations/types";
import { normalizedUrl } from "@/sections/integrations/signIn";

/** What the Add flow found at a URL or in an uploaded spec. */
export type DetectedApi =
  | {
      shape: "openapi";
      view: OpenApiConfigView;
      /** The base URL is not one server URL of the spec, so the admin
       * checks it. */
      baseUrlGuessed: boolean;
      needsPicker: boolean;
    }
  | {
      shape: "rest";
      baseUrl: string;
      /** Why Onyx could not check the URL, with the server's detail, or
       * that the URL answered 404. `blocked`: Onyx's network rules stopped
       * the request, and the detail says which rule. Null when the URL
       * answered and is not a spec or a GraphQL endpoint. */
      warning: {
        reason: "unreachable" | "tooLarge" | "notFound";
        detail: string;
        blocked?: boolean;
      } | null;
    }
  | {
      shape: "graphql";
      config: GraphQLConfig;
      /** The endpoint refused introspection with no sign-in, so the schema
       * is empty until the user adds the key or uploads the schema. */
      needsKey: boolean;
      /** The endpoint answered introspection with a GraphQL error, with the
       * message, so the schema is empty until the user tries again or
       * uploads the schema. */
      apiError: string | null;
    };

const OPERATION_PICKER_THRESHOLD = 30;

/** The largest spec or schema file, as the backend limits it. */
export const SPEC_MAX_SIZE_KB = 5 * 1024;

/** True when pasted or typed spec text is over `SPEC_MAX_SIZE_KB` in UTF-8. */
export function specTextTooLarge(text: string): boolean {
  return new Blob([text]).size > SPEC_MAX_SIZE_KB * 1024;
}

export interface SpecFile {
  name: string;
  text: string;
}

function isGraphQLFile(name: string): boolean {
  return /\.(graphql|graphqls|gql)$/i.test(name);
}

/**
 * Finds the kind of API. An uploaded `.graphql` file is a GraphQL schema for
 * the URL; another file is an OpenAPI spec. With only a URL: an OpenAPI spec
 * at the URL or under it, else a GraphQL endpoint that answers introspection
 * (or that refuses it with no sign-in, with `needsKey`, or answers it with a
 * GraphQL error, with `apiError`), else a REST base URL
 * with no spec. A URL that Onyx cannot GET, whose answer is over the spec
 * size limit, or that answers 404 is a REST base URL with the reason. Null
 * when the API needs a URL that is missing. Throws when the file is not a
 * spec that Onyx can add, the URL is a spec that Onyx cannot add, or a check
 * fails with no answer.
 */
export async function detectApi(
  url: string | null,
  file: SpecFile | null
): Promise<DetectedApi | null> {
  if (file && isGraphQLFile(file.name)) {
    return url
      ? graphqlResult({
          shape: "graphql",
          endpoint_url: url,
          graphql_schema: file.text,
        })
      : null;
  }
  if (file) {
    const view = await importOpenApiSpec({ openapi_document: file.text });
    if (!url || normalizedUrl(view.base_url) !== null)
      return openApiResult(view, url, null);
    // The spec's own server is the API. A relative one resolves against the
    // URL entered with the file; with none, that URL is the base, unless it
    // is where the spec file is. Either way, the admin checks it.
    return openApiResult(
      view,
      url,
      view.base_url.trim()
        ? specBaseUrl(view.base_url, url)
        : isSpecFileUrl(url)
          ? new URL(url).origin
          : apiBaseUrl(url)
    );
  }
  if (!url) return null;
  // A URL that answers 404 is likely mistyped, unless it is GraphQL.
  let notFound: Extract<DetectedApi, { shape: "rest" }>["warning"] = null;
  try {
    const view = await importOpenApiSpec({ spec_url: url });
    const result = openApiResult(view, view.spec_url ?? url, null);
    if (result) return result;
  } catch (error) {
    if (isUnreachable(error)) {
      return restResult(url, {
        reason: "unreachable",
        detail: error.message,
        blocked: error.info?.blocked === true,
      });
    }
    // Onyx stops reading at the size limit, before it knows if the answer is
    // a spec, so a REST base URL with a large answer stays possible.
    if (error instanceof FetchError && error.status === 413) {
      return restResult(url, { reason: "tooLarge", detail: error.message });
    }
    // A spec that Onyx cannot add, or a failed check, stops here. Else it is
    // not a spec; try GraphQL next.
    if (!isNotThisKind(error) || isSpecError(error)) throw error;
    if (error.info?.answer_status === 404) {
      notFound = { reason: "notFound", detail: error.message };
    }
  }
  try {
    return graphqlResult(await introspectGraphQL(url));
  } catch (error) {
    if (isNotThisKind(error) && error.info?.needs_key) {
      return { ...emptyGraphql(url), needsKey: true };
    }
    if (isNotThisKind(error) && error.info?.graphql_error) {
      return { ...emptyGraphql(url), apiError: error.message };
    }
    // The spec GET reached the URL: this is no GraphQL endpoint.
    if (!isNotThisKind(error) && !isUnreachable(error)) throw error;
    return restResult(url, notFound);
  }
}

function emptyGraphql(url: string): Extract<DetectedApi, { shape: "graphql" }> {
  return graphqlResult({
    shape: "graphql",
    endpoint_url: url,
    graphql_schema: "",
  });
}

function restResult(
  url: string,
  warning: Extract<DetectedApi, { shape: "rest" }>["warning"]
): DetectedApi {
  // A spec file URL is not the API's base URL; the user enters that. The
  // path of a URL that answered 404 is wrong, so the base starts at its
  // origin.
  return {
    shape: "rest",
    baseUrl: isSpecFileUrl(url)
      ? ""
      : warning?.reason === "notFound"
        ? new URL(url).origin
        : apiBaseUrl(url),
    warning,
  };
}

function isSpecFileUrl(url: string): boolean {
  return /\.(json|ya?ml)$/i.test(new URL(url).pathname);
}

/** The URL is blocked, timed out, failed to connect or gave a non-2xx
 * answer. */
function isUnreachable(error: unknown): error is FetchError {
  return error instanceof FetchError && error.status === 502;
}

function isSpecError(error: unknown): boolean {
  return (
    error instanceof FetchError && error.info?.error_code === "VALIDATION_ERROR"
  );
}

/** Onyx checked the URL and it is not this kind of API. Any other failure (no
 * permission, an Onyx error) is not an answer. */
export function isNotThisKind(error: unknown): error is FetchError {
  return error instanceof FetchError && error.status === 400;
}

/** A spec's server URL, resolved against the URL the spec came from when it
 * is relative. Null when it stays relative. */
export function specBaseUrl(
  baseUrl: string,
  specUrl: string | null
): string | null {
  if (normalizedUrl(baseUrl) !== null) return baseUrl.trim();
  if (!specUrl) return null;
  try {
    return apiBaseUrl(new URL(baseUrl.trim() || "/", specUrl).href);
  } catch {
    // A variable with no default in the port, such as `:{port}`, is no URL;
    // the admin sets it in the Base URL field.
    return apiBaseUrl(baseUrl.trim());
  }
}

/** The tool appends paths that start with "/", so drop a trailing one. */
function apiBaseUrl(url: string): string {
  return url.replace(/\/+$/, "");
}

/** A REST base URL to save: a valid http(s) URL with no trailing slash and
 * no server variable left, or null when the value is not one. */
export function restBaseUrl(value: string): string | null {
  return normalizedUrl(value) && serverVariable(value) === null
    ? apiBaseUrl(value.trim())
    : null;
}

/** `fallback` (a base that Onyx guessed for an upload) when given, else
 * the spec's server URL resolved against `url`, else the root of `url`. */
function openApiResult(
  view: OpenApiConfigView,
  url: string | null,
  fallback: string | null
): DetectedApi | null {
  const baseUrl = fallback ?? specBaseUrl(view.base_url, url);
  // Onyx fills server variables with their defaults; a "{" left in the URL is
  // a variable with no default. The admin sets it, or fixes a non-http(s) one.
  const baseUrlGuessed =
    fallback !== null ||
    !view.base_url.trim() ||
    view.base_url.includes("{") ||
    (baseUrl !== null && restBaseUrl(baseUrl) === null);
  return baseUrl
    ? {
        shape: "openapi",
        view: { ...view, base_url: baseUrl },
        baseUrlGuessed,
        needsPicker: view.endpoints.length > OPERATION_PICKER_THRESHOLD,
      }
    : null;
}

function graphqlResult(
  config: GraphQLConfig
): Extract<DetectedApi, { shape: "graphql" }> {
  return { shape: "graphql", config, needsKey: false, apiError: null };
}

/** Whether `value` has a server variable such as `{port}`, and its first
 * one. */
export function serverVariable(value: string): string | null {
  return /\{[^{}]+\}/.exec(value)?.[0] ?? null;
}
