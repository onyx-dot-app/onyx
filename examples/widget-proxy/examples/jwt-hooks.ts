// Example hooks: your app signs users in and gives the page a short-lived
// HS256 JWT whose `sub` is the user's ID. The page returns that JWT from the
// widget's `tokenProvider`, and the proxy verifies it with the same secret.
//
// Use it with PROXY_HOOKS_MODULE=./examples/jwt-hooks.ts and APP_JWT_SECRET.
// For RS256 or an identity provider's tokens, verify with that provider's
// public keys instead (for example with the `jose` package).

import { createHmac, timingSafeEqual } from "node:crypto";
import type { IncomingMessage } from "node:http";

import type { EndUser } from "../src/types.ts";

interface JwtClaims {
  sub: string;
  exp: number;
}

function decodeSegment(segment: string): unknown {
  return JSON.parse(Buffer.from(segment, "base64url").toString("utf8"));
}

/** The token's claims when its signature and expiry are valid, else null. */
export function verifyHs256Jwt(
  token: string,
  secret: string,
  nowSeconds: number = Date.now() / 1000
): JwtClaims | null {
  const segments = token.split(".");
  if (segments.length !== 3) return null;
  const [headerSegment, payloadSegment, signatureSegment] = segments as [
    string,
    string,
    string,
  ];

  const expected = createHmac("sha256", secret)
    .update(`${headerSegment}.${payloadSegment}`)
    .digest();
  const actual = Buffer.from(signatureSegment, "base64url");
  if (actual.length !== expected.length || !timingSafeEqual(actual, expected)) {
    return null;
  }

  try {
    const header = decodeSegment(headerSegment) as { alg?: unknown };
    const claims = decodeSegment(payloadSegment) as Partial<JwtClaims>;
    if (header.alg !== "HS256") return null;
    if (typeof claims.sub !== "string" || !claims.sub) return null;
    if (typeof claims.exp !== "number" || claims.exp <= nowSeconds) return null;
    // A token is not valid before its `nbf` time (RFC 7519).
    const { nbf } = claims as { nbf?: unknown };
    if (nbf !== undefined && (typeof nbf !== "number" || nbf > nowSeconds)) {
      return null;
    }
    return { sub: claims.sub, exp: claims.exp };
  } catch {
    return null;
  }
}

/** Signs an HS256 JWT. Your app server uses it to issue tokens. */
export function signHs256Jwt(
  claims: JwtClaims & Record<string, unknown>,
  secret: string
): string {
  const header = Buffer.from(JSON.stringify({ alg: "HS256", typ: "JWT" })).toString(
    "base64url"
  );
  const payload = Buffer.from(JSON.stringify(claims)).toString("base64url");
  const signature = createHmac("sha256", secret)
    .update(`${header}.${payload}`)
    .digest("base64url");
  return `${header}.${payload}.${signature}`;
}

export async function authenticate(
  _request: IncomingMessage,
  bearerToken: string | null
): Promise<EndUser | null> {
  const secret = process.env.APP_JWT_SECRET;
  if (!secret) {
    throw new Error("Set APP_JWT_SECRET to the secret your app signs JWTs with");
  }
  if (!bearerToken) return null;
  const claims = verifyHs256Jwt(bearerToken, secret);
  return claims ? { id: claims.sub } : null;
}
