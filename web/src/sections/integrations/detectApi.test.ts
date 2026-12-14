import { FetchError } from "@/lib/fetcher";
import {
  detectApi,
  restBaseUrl,
  serverVariable,
} from "@/sections/integrations/detectApi";

const mockImport = jest.fn();
const mockIntrospect = jest.fn();
jest.mock("@/lib/integrations/svc", () => ({
  importOpenApiSpec: (...args: unknown[]) => mockImport(...args),
  introspectGraphQL: (...args: unknown[]) => mockIntrospect(...args),
}));

function notThisKind(info: Record<string, unknown> = {}): FetchError {
  return new FetchError("No", 400, { detail: "No", ...info });
}

beforeEach(() => {
  mockImport.mockReset();
  mockIntrospect.mockReset();
});

test("a base URL with a server variable is not one to save", () => {
  expect(serverVariable("http://127.0.0.1:{port}/v1")).toBe("{port}");
  expect(restBaseUrl("https://api.example.com/{version}")).toBeNull();
  expect(restBaseUrl("https://api.example.com/v1/")).toBe(
    "https://api.example.com/v1"
  );
});

test("a URL that answers 404 is marked not found, with its origin as the base", async () => {
  mockImport.mockRejectedValue(notThisKind({ answer_status: 404 }));
  mockIntrospect.mockRejectedValue(notThisKind());
  expect(await detectApi("https://api.example.com/nothing/here", null)).toEqual(
    {
      shape: "rest",
      baseUrl: "https://api.example.com",
      warning: { reason: "notFound", detail: "No" },
    }
  );
});

test("a URL that is not a spec and answers 405 is a REST base URL", async () => {
  mockImport.mockRejectedValue(notThisKind({ answer_status: 405 }));
  mockIntrospect.mockRejectedValue(notThisKind());
  expect(await detectApi("https://api.example.com/v2", null)).toMatchObject({
    shape: "rest",
    warning: null,
  });
});

test("a GraphQL endpoint that needs a key is GraphQL with no schema", async () => {
  mockImport.mockRejectedValue(notThisKind({ answer_status: 401 }));
  mockIntrospect.mockRejectedValue(notThisKind({ needs_key: true }));
  expect(await detectApi("https://api.example.com/graphql", null)).toEqual({
    shape: "graphql",
    config: {
      shape: "graphql",
      endpoint_url: "https://api.example.com/graphql",
      graphql_schema: "",
    },
    queries: 0,
    mutations: 0,
    needsKey: true,
    apiError: null,
  });
});

test("a GraphQL endpoint that answers an error is GraphQL with the error", async () => {
  mockImport.mockRejectedValue(notThisKind({ answer_status: 404 }));
  mockIntrospect.mockRejectedValue(
    new FetchError("The API answered with an error: Down.", 400, {
      graphql_error: true,
    })
  );
  expect(await detectApi("https://api.example.com/err", null)).toMatchObject({
    shape: "graphql",
    config: { endpoint_url: "https://api.example.com/err", graphql_schema: "" },
    needsKey: false,
    apiError: "The API answered with an error: Down.",
  });
});

test("a URL that Onyx cannot reach is a REST base URL marked unreachable", async () => {
  mockImport.mockRejectedValue(new FetchError("Refused", 502, null));
  expect(await detectApi("https://api.example.com/v1", null)).toEqual({
    shape: "rest",
    baseUrl: "https://api.example.com/v1",
    warning: { reason: "unreachable", detail: "Refused", blocked: false },
  });
  expect(mockIntrospect).not.toHaveBeenCalled();
});

test("a URL that Onyx's network rules block is marked blocked", async () => {
  mockImport.mockRejectedValue(
    new FetchError("Onyx cannot fetch the spec: Not allowed.", 502, {
      blocked: true,
    })
  );
  expect(await detectApi("http://169.254.169.254/latest", null)).toMatchObject({
    warning: {
      reason: "unreachable",
      detail: "Onyx cannot fetch the spec: Not allowed.",
      blocked: true,
    },
  });
});

test("a spec file URL that Onyx cannot check gives no base URL", async () => {
  mockImport.mockRejectedValue(new FetchError("Too large", 413, null));
  expect(
    await detectApi("https://api.example.com/openapi.yaml", null)
  ).toMatchObject({ shape: "rest", baseUrl: "" });
});
