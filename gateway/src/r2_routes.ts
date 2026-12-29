import { timingSafeEqualToken } from "./auth";
import type { Env } from "./types";

export const MAX_WORKER_UPLOAD_BYTES = 104_857_600; // 100 MiB Workers Free HTTP body cap
const encoder = new TextEncoder();

function toBase64Url(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function fromBase64Url(value: string): Uint8Array | null {
  if (!/^[A-Za-z0-9\-_]+$/.test(value)) return null;
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((value.length + 3) % 4);
  try {
    const binary = atob(padded);
    const out = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) {
      out[i] = binary.charCodeAt(i);
    }
    return out;
  } catch {
    return null;
  }
}

function sanitizeR2Key(key: string): string | null {
  const cleaned = key.replace(/^\/+/, "");
  if (!cleaned || cleaned.includes("..") || cleaned.includes("\\")) return null;
  return cleaned;
}

async function importHmacKey(secret: string): Promise<CryptoKey> {
  return crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign", "verify"],
  );
}

async function signPayload(secret: string, payload: string): Promise<string> {
  const key = await importHmacKey(secret);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(payload)));
  return toBase64Url(sig);
}

async function verifyPayload(secret: string, payload: string, sigB64Url: string): Promise<boolean> {
  const sigBytes = fromBase64Url(sigB64Url);
  if (!sigBytes || sigBytes.length !== 32) return false;
  const expectedSig = await signPayload(secret, payload);
  const expectedBytes = fromBase64Url(expectedSig);
  if (!expectedBytes || expectedBytes.length !== 32) return false;
  return crypto.subtle.timingSafeEqual(sigBytes, expectedBytes);
}

export async function signMediaToken(secret: string, r2Key: string, ttlSeconds = 3600): Promise<string> {
  const safeKey = sanitizeR2Key(r2Key);
  if (!safeKey) throw new Error("Invalid R2 key");
  const exp = Math.floor(Date.now() / 1000) + ttlSeconds;
  const mac = await signPayload(secret, `media:${exp}:${safeKey}`);
  return `${exp}.${mac}`;
}

export async function verifyMediaToken(secret: string, token: string, r2Key: string): Promise<boolean> {
  const safeKey = sanitizeR2Key(r2Key);
  if (!safeKey) return false;
  const parts = token.split(".");
  if (parts.length !== 2) return false;
  const [expStr, mac] = parts;
  if (!/^\d+$/.test(expStr)) return false;
  const exp = Number(expStr);
  if (!Number.isSafeInteger(exp) || exp < Math.floor(Date.now() / 1000)) return false;
  return verifyPayload(secret, `media:${exp}:${safeKey}`, mac);
}

export async function buildSignedMediaUrl(
  origin: string,
  secret: string,
  r2Key: string,
  ttlSeconds = 3600,
): Promise<string> {
  const safeKey = sanitizeR2Key(r2Key);
  if (!safeKey) throw new Error("Invalid R2 key");
  const token = await signMediaToken(secret, safeKey, ttlSeconds);
  const encodedPath = safeKey.split("/").map(encodeURIComponent).join("/");
  return `${origin.replace(/\/+$/, "")}/media/${token}/${encodedPath}`;
}

export async function signUploadToken(
  secret: string,
  r2UploadKey: string,
  ttlSeconds = 1800,
): Promise<string> {
  const safeKey = sanitizeR2Key(r2UploadKey);
  if (!safeKey || !safeKey.startsWith("uploads/")) throw new Error("Upload key must start with uploads/");
  const exp = Math.floor(Date.now() / 1000) + ttlSeconds;
  const keyB64 = toBase64Url(encoder.encode(safeKey));
  const mac = await signPayload(secret, `upload:${exp}:${safeKey}`);
  return `${exp}.${keyB64}.${mac}`;
}

export async function verifyUploadToken(secret: string, token: string): Promise<string | null> {
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  const [expStr, keyB64, mac] = parts;
  if (!/^\d+$/.test(expStr)) return null;
  const exp = Number(expStr);
  if (!Number.isSafeInteger(exp) || exp < Math.floor(Date.now() / 1000)) return null;
  const keyBytes = fromBase64Url(keyB64);
  if (!keyBytes) return null;
  const r2Key = sanitizeR2Key(new TextDecoder().decode(keyBytes));
  if (!r2Key || !r2Key.startsWith("uploads/")) return null;
  const valid = await verifyPayload(secret, `upload:${exp}:${r2Key}`, mac);
  return valid ? r2Key : null;
}

export async function buildSignedUploadUrl(
  origin: string,
  secret: string,
  filename = "footage.mp4",
  ttlSeconds = 1800,
): Promise<{ r2_upload_key: string; upload_url: string; expires_in_s: number }> {
  const cleanName = filename.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 80) || "file.bin";
  const uploadId = crypto.randomUUID();
  const r2UploadKey = `uploads/${uploadId}/${cleanName}`;
  const token = await signUploadToken(secret, r2UploadKey, ttlSeconds);
  return {
    r2_upload_key: r2UploadKey,
    upload_url: `${origin.replace(/\/+$/, "")}/upload/${token}`,
    expires_in_s: ttlSeconds,
  };
}

function parseRangeHeader(header: string, size: number): { offset: number; length: number; start: number; end: number } | null {
  const match = /^bytes=(\d*)-(\d*)$/.exec(header.trim());
  if (!match) return null;
  const [, startStr, endStr] = match;
  if (!startStr && !endStr) return null;
  if (size === 0) return null;

  let start: number;
  let end: number;
  if (!startStr) {
    const suffix = Number(endStr);
    if (!Number.isInteger(suffix) || suffix <= 0) return null;
    start = Math.max(0, size - suffix);
    end = size - 1;
  } else {
    start = Number(startStr);
    end = endStr ? Math.min(size - 1, Number(endStr)) : size - 1;
  }
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= size || start > end) {
    return null;
  }
  return { offset: start, length: end - start + 1, start, end };
}

function renderUploadPage(): Response {
  const html = `<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>OneAll Studio Upload</title>
  <style>
    body{font-family:system-ui,-apple-system,sans-serif;max-width:520px;margin:48px auto;padding:0 20px;background:#0f1115;color:#eef2f7}
    .card{background:#181c24;border:1px solid #2b3242;border-radius:12px;padding:24px}
    input,button{width:100%;box-sizing:border-box;padding:12px;border-radius:8px;margin-top:12px;font-size:15px}
    input{background:#0f1115;color:#eef2f7;border:1px solid #353e52}
    button{background:#3b82f6;color:#fff;border:0;font-weight:600;cursor:pointer}
    small{color:#9aa4b2;display:block;margin-top:10px;line-height:1.45}
    pre{background:#0f1115;padding:10px;border-radius:8px;overflow:auto;font-size:12px;white-space:pre-wrap}
  </style>
</head>
<body>
  <div class="card">
    <h2>OneAll Studio — Upload Footage</h2>
    <small>Dán URL <code>/upload/:token</code> được AI cấp (tối đa 100 MB qua Worker; file lớn hơn 100 MB dùng R2 S3 Presigned PUT URL). File tự xóa sau 7 ngày.</small>
    <input id="url" type="url" placeholder="https://.../upload/..." />
    <input id="file" type="file" />
    <button id="btn">Upload lên R2</button>
    <pre id="out">Sẵn sàng.</pre>
  </div>
  <script>
    document.getElementById('btn').onclick = async () => {
      const out = document.getElementById('out');
      const url = document.getElementById('url').value.trim();
      const file = document.getElementById('file').files[0];
      if (!url || !file) { out.textContent = 'Vui lòng nhập upload URL và chọn file.'; return; }
      if (file.size > 104857600) { out.textContent = 'File > 100 MB: hãy dùng R2 S3 Presigned PUT URL.'; return; }
      out.textContent = 'Đang upload ' + Math.round(file.size / 1024) + ' KB...';
      const res = await fetch(url, { method: 'PUT', headers: { 'Content-Type': file.type || 'application/octet-stream' }, body: file });
      out.textContent = res.status + ' ' + await res.text();
    };
  </script>
</body>
</html>`;
  return new Response(html, {
    status: 200,
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" },
  });
}

export async function handleR2Routes(request: Request, env: Env): Promise<Response | null> {
  const url = new URL(request.url);
  const { pathname } = url;

  if (pathname === "/studio/upload" && request.method === "GET") {
    return renderUploadPage();
  }

  if (pathname.startsWith("/upload/") && request.method === "PUT") {
    const token = pathname.slice("/upload/".length);
    const r2Key = await verifyUploadToken(env.MEDIA_SIGNING_SECRET, token);
    if (!r2Key) {
      return Response.json({ ok: false, error: "Invalid or expired upload token" }, { status: 403 });
    }
    const contentLengthHeader = request.headers.get("Content-Length");
    const declaredLength = contentLengthHeader ? Number(contentLengthHeader) : null;
    if (declaredLength !== null && (!Number.isFinite(declaredLength) || declaredLength > MAX_WORKER_UPLOAD_BYTES)) {
      return Response.json(
        {
          ok: false,
          error: "File exceeds Cloudflare Workers 100 MB request body limit. Use R2 S3 Presigned PUT URL via Modal r2_storage.py.",
          max_bytes: MAX_WORKER_UPLOAD_BYTES,
        },
        { status: 413 },
      );
    }
    if (!request.body) {
      return Response.json({ ok: false, error: "Empty request body" }, { status: 400 });
    }
    const contentType = request.headers.get("Content-Type") || "application/octet-stream";
    const obj = await env.MEDIA_BUCKET.put(r2Key, request.body, {
      httpMetadata: { contentType },
    });
    return Response.json(
      {
        ok: true,
        r2_upload_key: r2Key,
        size_bytes: obj?.size ?? declaredLength ?? 0,
        etag: obj?.httpEtag ?? null,
      },
      { status: 200 },
    );
  }

  if (pathname.startsWith("/media/") && (request.method === "GET" || request.method === "HEAD")) {
    const rest = pathname.slice("/media/".length);
    const slashIdx = rest.indexOf("/");
    if (slashIdx <= 0) {
      return Response.json({ ok: false, error: "Malformed media URL" }, { status: 400 });
    }
    const token = rest.slice(0, slashIdx);
    const rawKey = rest.slice(slashIdx + 1);
    let r2Key: string;
    try {
      r2Key = rawKey.split("/").map(decodeURIComponent).join("/");
    } catch {
      return Response.json({ ok: false, error: "Invalid encoding in media key" }, { status: 400 });
    }
    const valid = await verifyMediaToken(env.MEDIA_SIGNING_SECRET, token, r2Key);
    if (!valid) {
      return Response.json({ ok: false, error: "Invalid or expired media token" }, { status: 403 });
    }

    const rangeHeader = request.headers.get("Range");
    if (rangeHeader) {
      const head = await env.MEDIA_BUCKET.head(r2Key);
      if (!head) return Response.json({ ok: false, error: "Object not found" }, { status: 404 });
      const parsed = parseRangeHeader(rangeHeader, head.size);
      if (!parsed) {
        return new Response(null, {
          status: 416,
          headers: { "Content-Range": `bytes */${head.size}`, "Accept-Ranges": "bytes" },
        });
      }
      const headers = new Headers();
      if (request.method === "HEAD") {
        head.writeHttpMetadata(headers);
        headers.set("Accept-Ranges", "bytes");
        headers.set("Content-Range", `bytes ${parsed.start}-${parsed.end}/${head.size}`);
        headers.set("Content-Length", String(parsed.length));
        headers.set("ETag", head.httpEtag);
        headers.set("Cache-Control", "private, max-age=300");
        return new Response(null, { status: 206, headers });
      }
      const obj = await env.MEDIA_BUCKET.get(r2Key, {
        range: { offset: parsed.offset, length: parsed.length },
      });
      if (!obj) return Response.json({ ok: false, error: "Object not found" }, { status: 404 });
      obj.writeHttpMetadata(headers);
      headers.set("Accept-Ranges", "bytes");
      headers.set("Content-Range", `bytes ${parsed.start}-${parsed.end}/${head.size}`);
      headers.set("Content-Length", String(parsed.length));
      headers.set("ETag", obj.httpEtag);
      headers.set("Cache-Control", "private, max-age=300");
      return new Response(obj.body, { status: 206, headers });
    }

    const obj = request.method === "HEAD"
      ? await env.MEDIA_BUCKET.head(r2Key)
      : await env.MEDIA_BUCKET.get(r2Key);
    if (!obj) return Response.json({ ok: false, error: "Object not found" }, { status: 404 });
    const headers = new Headers();
    obj.writeHttpMetadata(headers);
    headers.set("Accept-Ranges", "bytes");
    headers.set("Content-Length", String(obj.size));
    headers.set("ETag", obj.httpEtag);
    headers.set("Cache-Control", "private, max-age=300");
    const body = request.method === "HEAD" ? null : (obj as R2ObjectBody).body;
    return new Response(body, { status: 200, headers });
  }

  return null;
}

export async function handleInternalR2Routes(request: Request, env: Env): Promise<Response | null> {
  const url = new URL(request.url);
  if (
    url.pathname !== "/internal/r2-list" &&
    !url.pathname.startsWith("/internal/r2/") &&
    !url.pathname.startsWith("/internal/r2-mp/")
  ) {
    return null;
  }

  const secret = request.headers.get("X-Studio-Internal-Secret") ?? "";
  if (!secret || !(await timingSafeEqualToken(secret, env.STUDIO_INTERNAL_SECRET))) {
    return Response.json({ ok: false, error: "Unauthorized" }, { status: 401 });
  }

  if (url.pathname === "/internal/r2-list") {
    if (request.method !== "GET") {
      return Response.json({ ok: false, error: "Method Not Allowed" }, { status: 405 });
    }
    const rawPrefix = (url.searchParams.get("prefix") ?? "").replace(/^\/+/, "");
    if (rawPrefix.includes("..") || rawPrefix.includes("\\")) {
      return Response.json({ ok: false, error: "Invalid prefix" }, { status: 400 });
    }
    const cursor = url.searchParams.get("cursor") || undefined;
    const listed = await env.MEDIA_BUCKET.list({
      prefix: rawPrefix || undefined,
      cursor,
      limit: 500,
    });
    return Response.json({
      ok: true,
      objects: listed.objects.map((o) => ({
        key: o.key,
        size: o.size,
        etag: o.httpEtag,
        uploaded: o.uploaded?.toISOString?.() ?? null,
      })),
      truncated: listed.truncated,
      cursor: listed.truncated ? listed.cursor : null,
    });
  }

  if (url.pathname.startsWith("/internal/r2-mp/")) {
    const action = url.pathname.slice("/internal/r2-mp/".length);
    if (action === "create" && request.method === "POST") {
      const body = (await request.json().catch(() => ({}))) as { key?: string; content_type?: string };
      const r2Key = sanitizeR2Key(String(body.key ?? ""));
      if (!r2Key) return Response.json({ ok: false, error: "Invalid R2 key" }, { status: 400 });
      const contentType = String(body.content_type || "application/octet-stream");
      const mp = await env.MEDIA_BUCKET.createMultipartUpload(r2Key, {
        httpMetadata: { contentType },
      });
      return Response.json({ ok: true, key: r2Key, upload_id: mp.uploadId });
    }
    if (action === "part" && request.method === "PUT") {
      const r2Key = sanitizeR2Key(url.searchParams.get("key") ?? "");
      const uploadId = url.searchParams.get("upload_id") ?? "";
      const partNumber = Number(url.searchParams.get("part_number") ?? "0");
      if (!r2Key || !uploadId || !Number.isInteger(partNumber) || partNumber < 1 || partNumber > 10000) {
        return Response.json({ ok: false, error: "Invalid multipart part parameters" }, { status: 400 });
      }
      const contentLengthHeader = request.headers.get("Content-Length");
      const declaredLength = contentLengthHeader ? Number(contentLengthHeader) : null;
      if (declaredLength !== null && (!Number.isFinite(declaredLength) || declaredLength > MAX_WORKER_UPLOAD_BYTES)) {
        return Response.json({ ok: false, error: "Multipart part exceeds 100 MB Worker limit" }, { status: 413 });
      }
      if (!request.body) return Response.json({ ok: false, error: "Empty part body" }, { status: 400 });
      const mp = env.MEDIA_BUCKET.resumeMultipartUpload(r2Key, uploadId);
      const uploadedPart = await mp.uploadPart(partNumber, request.body);
      return Response.json({ ok: true, partNumber: uploadedPart.partNumber, etag: uploadedPart.etag });
    }
    if (action === "complete" && request.method === "POST") {
      const body = (await request.json().catch(() => ({}))) as {
        key?: string;
        upload_id?: string;
        parts?: Array<{ partNumber: number; etag: string }>;
      };
      const r2Key = sanitizeR2Key(String(body.key ?? ""));
      const uploadId = String(body.upload_id ?? "");
      const parts = Array.isArray(body.parts) ? body.parts : [];
      if (!r2Key || !uploadId || parts.length === 0) {
        return Response.json({ ok: false, error: "Invalid multipart complete payload" }, { status: 400 });
      }
      const mp = env.MEDIA_BUCKET.resumeMultipartUpload(r2Key, uploadId);
      const obj = await mp.complete(parts);
      return Response.json({ ok: true, r2_key: r2Key, size_bytes: obj.size });
    }
    if (action === "abort" && request.method === "POST") {
      const body = (await request.json().catch(() => ({}))) as { key?: string; upload_id?: string };
      const r2Key = sanitizeR2Key(String(body.key ?? ""));
      const uploadId = String(body.upload_id ?? "");
      if (r2Key && uploadId) {
        await env.MEDIA_BUCKET.resumeMultipartUpload(r2Key, uploadId).abort();
      }
      return Response.json({ ok: true });
    }
    return Response.json({ ok: false, error: "Unsupported multipart route" }, { status: 404 });
  }

  const rawKey = url.pathname.slice("/internal/r2/".length);
  let r2Key: string | null;
  try {
    r2Key = sanitizeR2Key(rawKey.split("/").map(decodeURIComponent).join("/"));
  } catch {
    return Response.json({ ok: false, error: "Invalid key encoding" }, { status: 400 });
  }
  if (!r2Key) {
    return Response.json({ ok: false, error: "Invalid R2 key" }, { status: 400 });
  }

  if (request.method === "PUT") {
    const contentLengthHeader = request.headers.get("Content-Length");
    const declaredLength = contentLengthHeader ? Number(contentLengthHeader) : null;
    if (declaredLength !== null && (!Number.isFinite(declaredLength) || declaredLength > MAX_WORKER_UPLOAD_BYTES)) {
      return Response.json({ ok: false, error: "Body exceeds 100 MB Worker limit; use boto3 R2 S3 API." }, { status: 413 });
    }
    if (!request.body) {
      return Response.json({ ok: false, error: "Empty request body" }, { status: 400 });
    }
    const contentType = request.headers.get("Content-Type") || "application/octet-stream";
    const obj = await env.MEDIA_BUCKET.put(r2Key, request.body, {
      httpMetadata: { contentType },
    });
    return Response.json({ ok: true, r2_key: r2Key, size_bytes: obj?.size ?? declaredLength ?? 0 });
  }

  if (request.method === "HEAD") {
    const head = await env.MEDIA_BUCKET.head(r2Key);
    if (!head) return Response.json({ ok: false, error: "Object not found" }, { status: 404 });
    const headers = new Headers();
    head.writeHttpMetadata(headers);
    headers.set("Content-Length", String(head.size));
    headers.set("ETag", head.httpEtag);
    return new Response(null, { status: 200, headers });
  }

  if (request.method === "GET") {
    const obj = await env.MEDIA_BUCKET.get(r2Key);
    if (!obj) return Response.json({ ok: false, error: "Object not found" }, { status: 404 });
    const headers = new Headers();
    obj.writeHttpMetadata(headers);
    headers.set("Content-Length", String(obj.size));
    headers.set("ETag", obj.httpEtag);
    return new Response(obj.body, { status: 200, headers });
  }

  if (request.method === "DELETE") {
    await env.MEDIA_BUCKET.delete(r2Key);
    return Response.json({ ok: true, deleted: r2Key });
  }

  return Response.json({ ok: false, error: "Method Not Allowed" }, { status: 405 });
}
