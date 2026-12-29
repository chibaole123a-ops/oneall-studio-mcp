import { env } from "cloudflare:workers";
import { describe, expect, it } from "vitest";
import {
  AUTH_RATE_LIMIT_MAX_FAILURES,
  checkAuthRateLimit,
  recordAuthFailure,
  sha256Hex,
  timingSafeEqualPassphraseHash,
  timingSafeEqualToken,
} from "../src/auth";
import type { Env } from "../src/types";

describe("Auth crypto & IP rate limiting", () => {
  it("verifies bearer tokens and SHA-256 passphrase hashes in constant time", async () => {
    expect(await timingSafeEqualToken("secret-abc", "secret-abc")).toBe(true);
    expect(await timingSafeEqualToken("secret-abc", "secret-xyz")).toBe(false);
    expect(await timingSafeEqualToken("", "secret-abc")).toBe(false);

    const expectedHex = await sha256Hex("test-owner-passphrase");
    expect(await timingSafeEqualPassphraseHash("test-owner-passphrase", expectedHex)).toBe(true);
    expect(await timingSafeEqualPassphraseHash("wrong-passphrase", expectedHex)).toBe(false);
    expect(await timingSafeEqualPassphraseHash("anything", "not-a-valid-hex")).toBe(false);
  });

  it("blocks IP after AUTH_RATE_LIMIT_MAX_FAILURES failures in STUDIO_KV", async () => {
    const typedEnv = env as unknown as Env;
    const ip = "203.0.113.42";
    expect((await checkAuthRateLimit(typedEnv, ip)).allowed).toBe(true);
    for (let i = 0; i < AUTH_RATE_LIMIT_MAX_FAILURES; i += 1) {
      await recordAuthFailure(typedEnv, ip);
    }
    const after = await checkAuthRateLimit(typedEnv, ip);
    expect(after.allowed).toBe(false);
    expect(after.failures).toBe(AUTH_RATE_LIMIT_MAX_FAILURES);
  });
});
