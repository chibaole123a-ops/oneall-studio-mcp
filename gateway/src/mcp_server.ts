import { McpServer, ResourceTemplate } from "@modelcontextprotocol/server";
import { createMcpHandler } from "agents/mcp/server";
import { z } from "zod";
import { STUDIO_CAPABILITIES, STUDIO_CHARTER, STUDIO_PROMPTS } from "./charter";
import { callGitHubBackendTool, fetchGitHubResource } from "./github_backend";
import { buildSignedMediaUrl, buildSignedUploadUrl } from "./r2_routes";
import { TOOL_SPECS } from "./schemas";
import type { Env, ModalToolResponse, StudioAuthProps } from "./types";

const MAX_BASE64_BYTES = 2_621_440; // 2.5 MiB decoded (~3.5 MB base64 JSON, under MCP SDK v2 4 MiB transport cap)
const MAX_MCP_BODY_BYTES = 4_000_000;
const MAX_INLINE_IMAGE_BYTES = 500 * 1024; // 500 KiB inline ImageContent cap
const MAX_INLINE_AUDIO_BYTES = 150 * 1024; // 150 KiB inline AudioContent cap

function estimateBase64Bytes(b64: string): number {
  const raw = b64.includes(",") ? b64.slice(b64.indexOf(",") + 1) : b64;
  const cleaned = raw.replace(/\s+/g, "");
  const padding = cleaned.endsWith("==") ? 2 : cleaned.endsWith("=") ? 1 : 0;
  return Math.max(0, Math.floor((cleaned.length * 3) / 4) - padding);
}

function isUrlLike(value: string): boolean {
  return value.startsWith("https://") || value.startsWith("http://") || value.startsWith("studio://");
}

function trimPayloadLeaves(
  value: unknown,
  maxStrLen: number,
  maxArrayLen: number,
  preserveUrls: boolean,
): unknown {
  if (typeof value === "string") {
    if (preserveUrls && isUrlLike(value)) return value;
    if (value.length <= maxStrLen) return value;
    return `${value.slice(0, Math.max(8, maxStrLen - 3))}...`;
  }
  if (Array.isArray(value)) {
    const sliced = value.slice(0, maxArrayLen).map((item) =>
      trimPayloadLeaves(item, maxStrLen, maxArrayLen, preserveUrls),
    );
    if (value.length > maxArrayLen) {
      sliced.push({ _truncated_items: value.length - maxArrayLen });
    }
    return sliced;
  }
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[k] = trimPayloadLeaves(v, maxStrLen, maxArrayLen, preserveUrls);
    }
    return out;
  }
  return value;
}

export function compactStructured(
  payload: Record<string, unknown>,
  maxLen = 2400,
): { compacted: Record<string, unknown>; text: string } {
  const full = JSON.stringify(payload);
  if (full.length <= maxLen) return { compacted: payload, text: full };

  const passes: Array<[number, number, boolean]> = [
    [400, 16, true],
    [200, 12, true],
    [120, 8, true],
    [72, 6, true],
    [48, 4, false],
  ];
  for (const [strCap, arrCap, keepUrls] of passes) {
    const trimmed = trimPayloadLeaves(payload, strCap, arrCap, keepUrls) as Record<string, unknown>;
    const candidate = JSON.stringify(trimmed);
    if (candidate.length <= maxLen) return { compacted: trimmed, text: candidate };
  }

  const minimal: Record<string, unknown> = {
    ok: payload.ok ?? true,
    summary: typeof payload.summary === "string" ? payload.summary.slice(0, 240) : "",
    ...(payload.status ? { status: payload.status } : {}),
    ...(payload.job_id ? { job_id: payload.job_id } : {}),
    ...(Array.isArray(payload.media_urls) && payload.media_urls.length
      ? { media_urls: payload.media_urls }
      : {}),
    ...(payload.next_step_hint
      ? { next_step_hint: String(payload.next_step_hint).slice(0, 200) }
      : {}),
    _truncated: true,
  };
  const minJson = JSON.stringify(minimal);
  if (minJson.length <= maxLen) return { compacted: minimal, text: minJson };
  const tiny: Record<string, unknown> = { ok: payload.ok ?? true, _truncated: true };
  return { compacted: tiny, text: JSON.stringify(tiny) };
}

export function compactText(payload: Record<string, unknown>, maxLen = 2400): string {
  return compactStructured(payload, maxLen).text;
}

async function formatToolContent(
  env: Env,
  origin: string,
  toolRes: ModalToolResponse,
  maxTextChars = 2400,
) {
  const mediaUrls: string[] = [];
  const content: Array<
    | { type: "text"; text: string }
    | { type: "image"; data: string; mimeType: string }
    | { type: "audio"; data: string; mimeType: string }
  > = [];

  for (const item of toolRes.media ?? []) {
    if (item.r2_key) {
      const ttlSeconds =
        item.r2_key.startsWith("outputs/") && !item.r2_key.includes("/qc/") ? 604800 : 86400;
      const url = await buildSignedMediaUrl(origin, env.MEDIA_SIGNING_SECRET, item.r2_key, ttlSeconds);
      mediaUrls.push(url);
    }
    if (item.inline_base64 && item.mime_type?.startsWith("image/")) {
      const byteLen = estimateBase64Bytes(item.inline_base64);
      if (byteLen > 0 && byteLen <= MAX_INLINE_IMAGE_BYTES) {
        const cleanB64 = item.inline_base64.includes(",")
          ? item.inline_base64.slice(item.inline_base64.indexOf(",") + 1)
          : item.inline_base64;
        content.push({ type: "image", data: cleanB64, mimeType: item.mime_type });
      }
    } else if (item.inline_base64 && item.mime_type?.startsWith("audio/")) {
      const byteLen = estimateBase64Bytes(item.inline_base64);
      if (byteLen > 0 && byteLen <= MAX_INLINE_AUDIO_BYTES) {
        const cleanB64 = item.inline_base64.includes(",")
          ? item.inline_base64.slice(item.inline_base64.indexOf(",") + 1)
          : item.inline_base64;
        content.push({ type: "audio", data: cleanB64, mimeType: item.mime_type });
      }
    }
  }

  const structured: Record<string, unknown> = {
    ok: toolRes.ok,
    summary: toolRes.summary,
    ...(toolRes.status ? { status: toolRes.status } : {}),
    ...(toolRes.job_id ? { job_id: toolRes.job_id } : {}),
    ...(toolRes.next_step_hint ? { next_step_hint: toolRes.next_step_hint } : {}),
    ...(toolRes.estimated_cost_usd !== undefined ? { estimated_cost_usd: toolRes.estimated_cost_usd } : {}),
    ...(mediaUrls.length ? { media_urls: mediaUrls } : {}),
    ...(toolRes.data ? { data: toolRes.data } : {}),
  };

  const { compacted, text } = compactStructured(structured, maxTextChars);
  content.unshift({ type: "text", text });
  return {
    content,
    structuredContent: compacted,
    ...(toolRes.ok ? {} : { isError: true }),
  };
}

export function createStudioMcpServer(
  env: Env,
  _ctx: ExecutionContext,
  authCtx: StudioAuthProps,
  origin: string,
): McpServer {
  const server = new McpServer(
    { name: "oneall-studio", version: "4.0.0" },
    { instructions: STUDIO_CHARTER },
  );

  for (const spec of TOOL_SPECS) {
    server.registerTool(
      spec.name,
      {
        title: spec.title,
        description: spec.description,
        inputSchema: spec.inputSchema,
        annotations: spec.annotations,
      },
      async (rawArgs) => {
        const args = rawArgs as Record<string, unknown>;

        if (spec.name === "ingest_asset" && args.source_type === "request_upload_url") {
          const filename = typeof args.filename === "string" ? args.filename : "asset.bin";
          const uploadInfo = await buildSignedUploadUrl(origin, env.MEDIA_SIGNING_SECRET, filename, 1800);
          const okPayload: Record<string, unknown> = {
            ok: true,
            status: "done",
            summary: `Issued signed R2 upload URL (<= 100 MB, expires in ${uploadInfo.expires_in_s}s).`,
            next_step_hint: `PUT binary to ${uploadInfo.upload_url}, then call ingest_asset(source_type="r2_upload_key", data="${uploadInfo.r2_upload_key}").`,
            data: { max_worker_upload_bytes: 104_857_600, ...uploadInfo },
          };
          return {
            content: [{ type: "text", text: JSON.stringify(okPayload) }],
            structuredContent: okPayload,
          };
        }

        if (spec.name === "ingest_asset" && args.source_type === "base64" && typeof args.data === "string") {
          const byteLen = estimateBase64Bytes(args.data);
          if (byteLen > MAX_BASE64_BYTES) {
            const filename = typeof args.filename === "string" ? args.filename : "asset.bin";
            const uploadInfo = await buildSignedUploadUrl(origin, env.MEDIA_SIGNING_SECRET, filename, 1800);
            const errPayload: Record<string, unknown> = {
              ok: false,
              status: "failed",
              summary: `base64 payload (${Math.round(byteLen / 1024)} KB) exceeds 2.5 MiB inline limit. Upload directly via R2 PUT URL (<=100 MB) and call ingest_asset(source_type="r2_upload_key").`,
              next_step_hint: `PUT binary to ${uploadInfo.upload_url}, then pass r2_upload_key="${uploadInfo.r2_upload_key}".`,
              data: { max_base64_bytes: MAX_BASE64_BYTES, received_bytes: byteLen, ...uploadInfo },
            };
            return {
              isError: true,
              content: [{ type: "text", text: JSON.stringify(errPayload) }],
              structuredContent: errPayload,
            };
          }
        }

        if (spec.name === "ingest_asset" && Array.isArray(args.items)) {
          let totalB64Bytes = 0;
          let oversizedFile = "asset.bin";
          let oversizedBytes = 0;
          for (const rawItem of args.items) {
            if (!rawItem || typeof rawItem !== "object") continue;
            const item = rawItem as Record<string, unknown>;
            if (item.source_type === "base64" && typeof item.data === "string") {
              const bLen = estimateBase64Bytes(item.data);
              totalB64Bytes += bLen;
              if (bLen > MAX_BASE64_BYTES && oversizedBytes === 0) {
                oversizedBytes = bLen;
                oversizedFile = typeof item.filename === "string" ? item.filename : "asset.bin";
              }
            }
          }
          if (oversizedBytes > 0 || totalB64Bytes > MAX_BASE64_BYTES) {
            const received = Math.max(oversizedBytes, totalB64Bytes);
            const uploadInfo = await buildSignedUploadUrl(origin, env.MEDIA_SIGNING_SECRET, oversizedFile, 1800);
            const errPayload: Record<string, unknown> = {
              ok: false,
              status: "failed",
              summary: `Batch base64 payload (${Math.round(received / 1024)} KB) exceeds 2.5 MiB inline limit. Upload large binaries via R2 PUT URL (<=100 MB) and reference via r2_upload_key.`,
              next_step_hint: `PUT binary to ${uploadInfo.upload_url}, then pass r2_upload_key="${uploadInfo.r2_upload_key}".`,
              data: { max_base64_bytes: MAX_BASE64_BYTES, received_bytes: received, ...uploadInfo },
            };
            return {
              isError: true,
              content: [{ type: "text", text: JSON.stringify(errPayload) }],
              structuredContent: errPayload,
            };
          }
        }

        const toolRes = await callGitHubBackendTool(env, spec.name, args, authCtx);
        const maxTextChars =
          (spec.name === "studio_knowledge" && args.action === "read") ||
          (spec.name === "project_workspace" &&
            (args.action === "read_file" || args.action === "trace_report" || args.action === "list_projects"))
            ? 8000
            : spec.name === "research_and_trends" ||
                spec.name === "fetch_or_call_media" ||
                spec.name === "job_status" ||
                (spec.name === "audio_and_timing" && args.action === "list_voices")
              ? 6000
              : 2400;
        return formatToolContent(env, origin, toolRes, maxTextChars);
      },
    );
  }

  server.registerResource(
    "charter",
    "studio://charter",
    { title: "Workstation Charter", description: "OneAll Cloud Video Workstation v17.0 overview.", mimeType: "text/plain" },
    async (uri) => ({ contents: [{ uri: uri.href, text: STUDIO_CHARTER }] }),
  );
  server.registerResource(
    "capabilities",
    "studio://capabilities",
    { title: "Native Capabilities", description: "Flat inventory of installed native libraries and cloud tools.", mimeType: "text/markdown" },
    async (uri) => ({ contents: [{ uri: uri.href, text: STUDIO_CAPABILITIES }] }),
  );
  server.registerResource(
    "skill",
    "studio://skill",
    { title: "OneAll Studio Skill", description: "Single unified 5-step video production skill (oneall-studio/SKILL.md).", mimeType: "text/markdown" },
    async (uri) => {
      const res = await callGitHubBackendTool(
        env,
        "studio_knowledge",
        { action: "read", scope: "skills", path: "oneall-studio/SKILL.md" },
        authCtx,
      );
      const dataObj = res.data as Record<string, unknown> | undefined;
      const text = typeof dataObj?.content === "string" ? dataObj.content : JSON.stringify(res, null, 2);
      return { contents: [{ uri: uri.href, mimeType: "text/markdown", text }] };
    },
  );
  server.registerResource(
    "skills",
    "studio://skills",
    { title: "Studio Skills Index", description: "Skills index.json in R2 brain.", mimeType: "application/json" },
    async (uri) => {
      const res = await fetchGitHubResource(env, "skills");
      return { contents: [{ uri: uri.href, text: res.text }] };
    },
  );
  server.registerResource(
    "providers",
    "studio://providers",
    { title: "Studio Providers Registry", description: "External API adapters registry (providers.json).", mimeType: "application/json" },
    async (uri) => {
      const res = await fetchGitHubResource(env, "providers");
      return { contents: [{ uri: uri.href, text: res.text }] };
    },
  );
  server.registerResource(
    "project-status",
    new ResourceTemplate("studio://projects/{project_id}/status", { list: undefined }),
    {
      title: "Project Status Template",
      description: "Live dashboard & file status for a project on R2.",
      mimeType: "application/json",
    },
    async (uri, variables) => {
      const rawId = Array.isArray(variables.project_id) ? variables.project_id[0] : variables.project_id;
      const projectId = String(rawId ?? "").trim();
      const res = await callGitHubBackendTool(
        env,
        "project_workspace",
        { action: "status", project_id: projectId },
        authCtx,
      );
      return {
        contents: [{ uri: uri.href, mimeType: "application/json", text: JSON.stringify(res, null, 2) }],
      };
    },
  );
  server.registerResource(
    "skill-doc",
    new ResourceTemplate("studio://skills/{skill_name}", {
      list: async () => ({
        resources: [
          {
            uri: "studio://skills/oneall-studio",
            name: "oneall-studio",
            title: "OneAll Studio — 5-Step Production Skill (v17.0)",
            mimeType: "text/markdown",
          },
        ],
      }),
    }),
    {
      title: "Skill Document Template",
      description: "Read a named skill (default: oneall-studio).",
      mimeType: "text/markdown",
    },
    async (uri, variables) => {
      const rawName = Array.isArray(variables.skill_name) ? variables.skill_name[0] : variables.skill_name;
      const skillName = String(rawName ?? "oneall-studio").trim() || "oneall-studio";
      const res = await callGitHubBackendTool(
        env,
        "studio_knowledge",
        { action: "read", scope: "skills", path: `${skillName}/SKILL.md` },
        authCtx,
      );
      const dataObj = res.data as Record<string, unknown> | undefined;
      const text = typeof dataObj?.content === "string" ? dataObj.content : JSON.stringify(res, null, 2);
      return {
        contents: [{ uri: uri.href, mimeType: "text/markdown", text }],
      };
    },
  );

  for (const [name, prompt] of Object.entries(STUDIO_PROMPTS)) {
    const shape: Record<string, z.ZodType> = {};
    for (const arg of prompt.arguments) {
      shape[arg.name] = arg.required
        ? z.string().describe(arg.description)
        : z.string().optional().describe(arg.description);
    }
    server.registerPrompt(
      name,
      {
        title: name,
        description: prompt.description,
        argsSchema: z.object(shape),
      },
      async (args) => ({
        messages: [
          {
            role: "user" as const,
            content: {
              type: "text" as const,
              text: prompt.template(args as Record<string, string | undefined>),
            },
          },
        ],
      }),
    );
  }

  return server;
}

export async function handleMcpRequest(
  request: Request,
  env: Env,
  ctx: ExecutionContext,
  authCtx: StudioAuthProps,
): Promise<Response> {
  const origin = new URL(request.url).origin;
  const declaredLen = Number(request.headers.get("Content-Length") ?? "0");
  if (Number.isFinite(declaredLen) && declaredLen > MAX_MCP_BODY_BYTES) {
    const uploadInfo = await buildSignedUploadUrl(origin, env.MEDIA_SIGNING_SECRET, "upload.bin", 1800);
    return Response.json(
      {
        ok: false,
        error: "MCP JSON-RPC body exceeds 4 MiB transport limit. Upload directly via signed R2 PUT URL (<= 100 MB) then call ingest_asset(source_type='r2_upload_key').",
        max_mcp_body_bytes: MAX_MCP_BODY_BYTES,
        ...uploadInfo,
      },
      { status: 413 },
    );
  }
  const handler = createMcpHandler(
    () => createStudioMcpServer(env, ctx, authCtx, origin),
    {
      route: "/mcp",
      allowedHostnames: ["oneall-studio-mcp.chibaole123a.workers.dev", "localhost", "127.0.0.1"],
      authContext: { props: authCtx },
    },
  );
  const res = await handler(request, env, ctx);
  if (res.status === 413) {
    const uploadInfo = await buildSignedUploadUrl(origin, env.MEDIA_SIGNING_SECRET, "upload.bin", 1800);
    return Response.json(
      {
        ok: false,
        error: "MCP JSON-RPC body exceeds 4 MiB transport limit. Upload directly via signed R2 PUT URL (<= 100 MB) then call ingest_asset(source_type='r2_upload_key').",
        max_mcp_body_bytes: MAX_MCP_BODY_BYTES,
        ...uploadInfo,
      },
      { status: 413 },
    );
  }
  return res;
}
