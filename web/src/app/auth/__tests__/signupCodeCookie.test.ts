/** The proxy keeps the code from a Cloud sign-up link in a cookie, so the code
 * is still there after an IdP redirect or a visit to the login page. */
import { NextRequest } from "next/server";
import { proxy } from "@/proxy";
import { SIGNUP_CODE_COOKIE_NAME, SIGNUP_CODE_PARAM } from "@/lib/auth/paths";

const APP_DOMAIN = "https://onyx.example.com";

async function setCookieFor(path: string): Promise<string | null> {
  const response = await proxy(new NextRequest(`${APP_DOMAIN}${path}`));
  return response.headers.get("set-cookie");
}

describe("proxy keeps a sign-up link's code", () => {
  test("sets the cookie from the link", async () => {
    const setCookie = await setCookieFor(
      `/auth/signup?${SIGNUP_CODE_PARAM}=spring-launch`
    );

    expect(setCookie).toContain(`${SIGNUP_CODE_COOKIE_NAME}=spring-launch`);
    const attributes = setCookie?.toLowerCase() ?? "";
    expect(attributes).toContain("path=/");
    expect(attributes).toContain("httponly");
    // Lax, so the cookie comes back with the IdP's redirect.
    expect(attributes).toContain("samesite=lax");
    expect(attributes).toContain("max-age=2592000");
  });

  test("sets no cookie without a code, or with an empty one", async () => {
    expect(await setCookieFor("/auth/signup")).toBeNull();
    expect(await setCookieFor(`/auth/signup?${SIGNUP_CODE_PARAM}=`)).toBeNull();
  });

  test("ignores the parameter outside the auth pages", async () => {
    expect(
      await setCookieFor(`/app?${SIGNUP_CODE_PARAM}=spring-launch`)
    ).toBeNull();
  });
});
