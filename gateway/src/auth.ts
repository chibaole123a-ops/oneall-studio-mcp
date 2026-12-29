import { AuthorizationError, type ConsentDescription, type OAuthHelpers } from "@cloudflare/workers-oauth-provider";
import type { Env, StudioAuthProps } from "./types";

const encoder = new TextEncoder();
export const AUTH_RATE_LIMIT_MAX_FAILURES = 20;
export const AUTH_RATE_LIMIT_WINDOW_S = 900;

export async function sha256Bytes(input: string): Promise<Uint8Array> {
  const digest = await crypto.subtle.digest("SHA-256", encoder.encode(input));
  return new Uint8Array(digest);
}

export async function sha256Hex(input: string): Promise<string> {
  const bytes = await sha256Bytes(input);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

function hexToBytes(hex: string): Uint8Array | null {
  const normalized = hex.trim().toLowerCase();
  if (!/^[0-9a-f]{64}$/.test(normalized)) return null;
  const out = new Uint8Array(32);
  for (let i = 0; i < 32; i += 1) {
    out[i] = parseInt(normalized.slice(i * 2, i * 2 + 2), 16);
  }
  return out;
}

export async function timingSafeEqualToken(input: string, expected: string): Promise<boolean> {
  if (!input || !expected) return false;
  const [a, b] = await Promise.all([sha256Bytes(input), sha256Bytes(expected)]);
  return crypto.subtle.timingSafeEqual(a, b);
}

export async function timingSafeEqualPassphraseHash(
  passphrase: string,
  expectedSha256Hex: string,
): Promise<boolean> {
  if (!passphrase || !expectedSha256Hex) return false;
  const expectedBytes = hexToBytes(expectedSha256Hex);
  if (!expectedBytes) return false;
  const actualBytes = await sha256Bytes(passphrase);
  return crypto.subtle.timingSafeEqual(actualBytes, expectedBytes);
}

export function extractBearerToken(request: Request): string | null {
  const header = request.headers.get("Authorization");
  if (!header) return null;
  const match = /^Bearer\s+(\S+)$/i.exec(header.trim());
  return match ? match[1] : null;
}

async function rateLimitKey(ip: string): Promise<string> {
  const hex = await sha256Hex(`rl:${ip || "unknown"}`);
  return `rl:auth:${hex.slice(0, 16)}`;
}

export async function checkAuthRateLimit(env: Env, ip: string): Promise<{ allowed: boolean; failures: number }> {
  const key = await rateLimitKey(ip);
  const raw = await env.STUDIO_KV.get(key);
  const failures = raw ? Number(raw) : 0;
  const safeFailures = Number.isFinite(failures) && failures > 0 ? failures : 0;
  return { allowed: safeFailures < AUTH_RATE_LIMIT_MAX_FAILURES, failures: safeFailures };
}

export async function recordAuthFailure(env: Env, ip: string): Promise<number> {
  const key = await rateLimitKey(ip);
  const raw = await env.STUDIO_KV.get(key);
  const next = (raw && Number.isFinite(Number(raw)) ? Number(raw) : 0) + 1;
  await env.STUDIO_KV.put(key, String(next), { expirationTtl: AUTH_RATE_LIMIT_WINDOW_S });
  return next;
}

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderConsentPage(details: ConsentDescription, handle: string, errorMsg?: string): string {
  const clientName = escapeHtml(details.clientName || details.clientId || "MCP Client");
  const domainLine = details.clientDomain
    ? `<p>Tên miền đã xác minh: <code>${escapeHtml(details.clientDomain)}</code></p>`
    : "";
  const redirectHost = escapeHtml(details.redirectHost || "");
  const loopbackWarn = details.redirectIsLoopback
    ? `<p class="err">Cảnh báo: redirect về máy cục bộ (loopback). Chỉ xác nhận nếu bạn vừa khởi tạo kết nối trên máy mình.</p>`
    : "";
  const scopes = (details.scope?.length ? details.scope : ["studio:all", "offline_access"])
    .map((s) => `<li><code>${escapeHtml(s)}</code></li>`)
    .join("");
  const errHtml = errorMsg ? `<p class="err">${escapeHtml(errorMsg)}</p>` : "";
  return `<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Authorize OneAll Studio MCP</title>
  <style>
    body{font-family:system-ui,-apple-system,sans-serif;max-width:440px;margin:56px auto;padding:0 20px;background:#0f1115;color:#eef2f7}
    .card{background:#181c24;border:1px solid #2b3242;border-radius:12px;padding:24px}
    h1{font-size:20px;margin:0 0 12px}
    p,li{font-size:14px;color:#b8c2d1;line-height:1.5}
    .err{color:#f87171;background:#3a1d24;padding:8px 12px;border-radius:6px}
    input{width:100%;box-sizing:border-box;padding:11px;border-radius:8px;border:1px solid #353e52;background:#0f1115;color:#fff;margin-top:10px}
    .actions{display:flex;gap:10px;margin-top:14px}
    button{flex:1;padding:11px;border-radius:8px;border:0;font-weight:600;cursor:pointer}
    .approve{background:#3b82f6;color:#fff}
    .deny{background:#2b3242;color:#eef2f7}
    code{color:#93c5fd}
  </style>
</head>
<body>
  <div class="card">
    <h1>Kết nối OneAll Studio MCP</h1>
    <p>Ứng dụng <strong>${clientName}</strong>${redirectHost ? ` (redirect: <code>${redirectHost}</code>)` : ""} yêu cầu quyền truy cập:</p>
    ${domainLine}
    ${loopbackWarn}
    <ul>${scopes}</ul>
    ${errHtml}
    <form method="POST" action="/authorize">
      <input type="hidden" name="handle" value="${escapeHtml(handle)}" />
      <label for="passphrase">Passphrase chủ xưởng</label>
      <input id="passphrase" name="passphrase" type="password" autocomplete="current-password" required />
      <div class="actions">
        <button class="approve" type="submit" name="decision" value="approve">Cho phép</button>
        <button class="deny" type="submit" name="decision" value="deny" formnovalidate>Từ chối</button>
      </div>
    </form>
  </div>
</body>
</html>`;
}

export async function handleAuthorize(
  request: Request,
  env: Env,
  oauth: OAuthHelpers,
): Promise<Response> {
  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  try {
    if (request.method === "GET") {
      const authRequest = await oauth.parseAuthRequest(request);
      const details = await oauth.describeConsent(authRequest);
      const consent = await oauth.beginConsent(authRequest);
      consent.headers.set("Content-Type", "text/html; charset=utf-8");
      consent.headers.set("Cache-Control", "no-store");
      return new Response(renderConsentPage(details, consent.handle), { headers: consent.headers });
    }

    if (request.method === "POST") {
      const limit = await checkAuthRateLimit(env, ip);
      if (!limit.allowed) {
        return new Response("Too many failed passphrase attempts. Try again later.", { status: 429 });
      }
      const form = await request.formData();
      const handle = String(form.get("handle") ?? "");
      if (form.get("decision") !== "approve") {
        const denied = await oauth.denyConsent(request, handle);
        return new Response(null, { status: 302, headers: denied.headers });
      }
      const passphrase = String(form.get("passphrase") ?? "");
      const ok = await timingSafeEqualPassphraseHash(passphrase, env.STUDIO_OWNER_PASSPHRASE_HASH);
      if (!ok) {
        await recordAuthFailure(env, ip);
        return new Response(
          "<html><body style='font-family:system-ui;background:#0f1115;color:#f87171;padding:40px'><h2>Passphrase không đúng</h2><p>Vui lòng quay lại và thử lại.</p></body></html>",
          { status: 401, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } },
        );
      }

      const approved = await oauth.approveConsent(request, handle);
      const props: StudioAuthProps = { userId: "owner", role: "owner", authMethod: "oauth" };
      const { redirectTo } = await oauth.completeAuthorization({
        request: approved.request,
        userId: "owner",
        metadata: { label: "OneAll Studio Owner" },
        scope: approved.request.scope.length ? approved.request.scope : ["studio:all", "offline_access"],
        props,
      });
      approved.headers.set("Location", redirectTo);
      return new Response(null, { status: 302, headers: approved.headers });
    }

    return new Response("Method Not Allowed", { status: 405 });
  } catch (error) {
    if (error instanceof AuthorizationError) {
      if (error.redirectTo) return Response.redirect(error.redirectTo, 302);
      return new Response(error.description, { status: 400 });
    }
    throw error;
  }
}
