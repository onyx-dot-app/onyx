import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { signHs256Jwt, verifyHs256Jwt } from "../examples/jwt-hooks.ts";

const SECRET = "test-secret";
const NOW = 1_800_000_000;

function token(claims: Record<string, unknown>, secret = SECRET): string {
  return signHs256Jwt({ sub: "user-1", exp: NOW + 60, ...claims }, secret);
}

describe("verifyHs256Jwt", () => {
  it("accepts a valid token", () => {
    assert.deepEqual(verifyHs256Jwt(token({}), SECRET, NOW), {
      sub: "user-1",
      exp: NOW + 60,
    });
  });

  it("rejects a token signed with another secret", () => {
    assert.equal(verifyHs256Jwt(token({}, "other"), SECRET, NOW), null);
  });

  it("rejects an expired token", () => {
    assert.equal(verifyHs256Jwt(token({ exp: NOW - 1 }), SECRET, NOW), null);
  });

  it("rejects a token before its nbf time", () => {
    assert.equal(verifyHs256Jwt(token({ nbf: NOW + 1 }), SECRET, NOW), null);
    assert.notEqual(verifyHs256Jwt(token({ nbf: NOW }), SECRET, NOW), null);
  });

  it("rejects a token whose payload was changed", () => {
    const [header, , signature] = token({}).split(".");
    const forgedPayload = Buffer.from(
      JSON.stringify({ sub: "admin", exp: NOW + 60 })
    ).toString("base64url");
    assert.equal(
      verifyHs256Jwt(`${header}.${forgedPayload}.${signature}`, SECRET, NOW),
      null
    );
  });

  it("rejects malformed tokens", () => {
    for (const value of ["", "a.b", "a.b.c", "not-a-jwt"]) {
      assert.equal(verifyHs256Jwt(value, SECRET, NOW), null, value);
    }
  });
});
