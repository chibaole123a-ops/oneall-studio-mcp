import { exports } from "cloudflare:workers";
import { describe, expect, it } from "vitest";
import {
  buildSignedMediaUrl,
  buildSignedUploadUrl,
  MAX_WORKER_UPLOAD_BYTES,
  signMediaToken,
  signUploadToken,
} from "../src/r2_routes";

const BASE = "https://oneall-studio-mcp.chibaole123a.workers.dev";
const SECRET = "test-media-signing-secret-only-for-vitest";
const selfFetch = (input: string, init?: RequestInit) =>
  (exports as unknown as { default: Fetcher }).default.fetch(input, init);

describe("R2 signed upload & streaming routes", () => {
  it("streams PUT /upload/:token into R2 and serves GET /media/:token/* with Range 206", async () => {
    const upload = await buildSignedUploadUrl(BASE, SECRET, "clip.txt", 300);
    const putRes = await selfFetch(upload.upload_url, {
      method: "PUT",
      headers: { "Content-Type": "text/plain" },
      body: "0123456789abcdef",
    });
    expect(putRes.status).toBe(200);
    const putJson = (await putRes.json()) as { ok: boolean; r2_upload_key: string; size_bytes: number };
    expect(putJson.ok).toBe(true);
    expect(putJson.r2_upload_key).toBe(upload.r2_upload_key);
    expect(putJson.size_bytes).toBe(16);

    const mediaUrl = await buildSignedMediaUrl(BASE, SECRET, upload.r2_upload_key, 300);
    const fullGet = await selfFetch(mediaUrl);
    expect(fullGet.status).toBe(200);
    expect(await fullGet.text()).toBe("0123456789abcdef");

    const rangeGet = await selfFetch(mediaUrl, {
      headers: { Range: "bytes=2-6" },
    });
    expect(rangeGet.status).toBe(206);
    expect(rangeGet.headers.get("Content-Range")).toBe("bytes 2-6/16");
    expect(await rangeGet.text()).toBe("23456");

    const rangeHead = await selfFetch(mediaUrl, {
      method: "HEAD",
      headers: { Range: "bytes=2-6" },
    });
    expect(rangeHead.status).toBe(206);
    expect(rangeHead.headers.get("Content-Range")).toBe("bytes 2-6/16");
    expect(rangeHead.headers.get("Content-Length")).toBe("5");
    expect(await rangeHead.text()).toBe("");

    // Wrong key using valid token must fail with 403
    const validToken = await signMediaToken(SECRET, upload.r2_upload_key, 300);
    const wrongKeyRes = await selfFetch(`${BASE}/media/${validToken}/uploads/other/file.txt`);
    expect(wrongKeyRes.status).toBe(403);

    // Expired token must fail with 403
    const expiredToken = await signMediaToken(SECRET, upload.r2_upload_key, -10);
    const expiredRes = await selfFetch(`${BASE}/media/${expiredToken}/${upload.r2_upload_key}`);
    expect(expiredRes.status).toBe(403);
  });

  it("rejects tampered upload tokens and payloads > 100 MB with 403 / 413", async () => {
    const badPut = await selfFetch(`${BASE}/upload/invalid.token.sig`, {
      method: "PUT",
      body: "hello",
    });
    expect(badPut.status).toBe(403);

    const token = await signUploadToken(SECRET, "uploads/big/video.mp4", 300);
    const tooLarge = await selfFetch(`${BASE}/upload/${token}`, {
      method: "PUT",
      headers: { "Content-Length": String(MAX_WORKER_UPLOAD_BYTES + 1) },
      body: "x",
    });
    expect(tooLarge.status).toBe(413);
  });

  it("renders GET /studio/upload page", async () => {
    const res = await selfFetch(`${BASE}/studio/upload`);
    expect(res.status).toBe(200);
    expect(await res.text()).toContain("OneAll Studio — Upload Footage");
  });

  it("protects /internal/r2/* with X-Studio-Internal-Secret", async () => {
    const url = `${BASE}/internal/r2/outputs/_test_01/check.txt`;
    const unauth = await selfFetch(url, { method: "PUT", body: "hello" });
    expect(unauth.status).toBe(401);

    const headers = { "X-Studio-Internal-Secret": "test-internal-secret-only-for-vitest" };
    const putRes = await selfFetch(url, {
      method: "PUT",
      headers: { ...headers, "Content-Type": "text/plain" },
      body: "internal-ok",
    });
    expect(putRes.status).toBe(200);

    const getRes = await selfFetch(url, { headers });
    expect(getRes.status).toBe(200);
    expect(await getRes.text()).toBe("internal-ok");

    const delRes = await selfFetch(url, { method: "DELETE", headers });
    expect(delRes.status).toBe(200);
    const missingRes = await selfFetch(url, { headers });
    expect(missingRes.status).toBe(404);
  });
});
