import { env, exports } from "cloudflare:workers";
import { afterEach, describe, expect, it, vi } from "vitest";
import { STUDIO_CHARTER } from "../src/charter";
import type { Env } from "../src/types";

const BASE = "https://oneall-studio-mcp.chibaole123a.workers.dev";
const BEARER = "test-bearer-token-only-for-vitest";
const selfFetch = (input: string, init?: RequestInit) =>
  (exports as unknown as { default: Fetcher }).default.fetch(input, init);

function authHeaders(extra: Record<string, string> = {}): HeadersInit {
  return {
    Authorization: `Bearer ${BEARER}`,
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
    ...extra,
  };
}

async function rpc(method: string, params?: Record<string, unknown>, id = 1) {
  const res = await selfFetch(`${BASE}/mcp`, {
    method: "POST",
    headers: authHeaders({ Host: "oneall-studio-mcp.chibaole123a.workers.dev" }),
    body: JSON.stringify({ jsonrpc: "2.0", id, method, ...(params ? { params } : {}) }),
  });
  const text = await res.text();
  if (res.status !== 200) {
    throw new Error(`RPC ${method} returned ${res.status}: ${text}`);
  }
  let json: Record<string, unknown> | null = null;
  if (text.trim().startsWith("{")) {
    json = JSON.parse(text) as Record<string, unknown>;
  } else {
    const dataLine = text.split("\n").find((l: string) => l.startsWith("data:"));
    if (dataLine) json = JSON.parse(dataLine.slice(5).trim()) as Record<string, unknown>;
  }
  return { res, json, text };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Gateway health & OAuth discovery", () => {
  it("serves GET /health with v17.0 GitHub Actions backend", async () => {
    const res = await selfFetch(`${BASE}/health`);
    expect(res.status).toBe(200);
    const body = (await res.json()) as { ok: boolean; service: string; studio_version: string; compute_backend: string };
    expect(body.ok).toBe(true);
    expect(body.service).toBe("oneall-studio-mcp");
    expect(body.studio_version).toBe("17.0");
    expect(body.compute_backend).toBe("github_actions");
  });

  it("rejects unauthenticated /mcp with 401 and exposes RFC 9728 / AS metadata", async () => {
    const unauth = await selfFetch(`${BASE}/mcp`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list" }),
    });
    expect(unauth.status).toBe(401);
    expect(unauth.headers.get("WWW-Authenticate") ?? "").toContain("Bearer");

    const prm = await selfFetch(`${BASE}/.well-known/oauth-protected-resource/mcp`);
    expect(prm.status).toBe(200);
    const asMeta = await selfFetch(`${BASE}/.well-known/oauth-authorization-server`);
    expect(asMeta.status).toBe(200);
    const asJson = (await asMeta.json()) as { client_id_metadata_document_supported?: boolean };
    expect(asJson.client_id_metadata_document_supported).toBe(true);
  });
});

describe("Static Bearer wrapper & OneAll v17 clean MCP surface", () => {
  it("lists 13 neutral tools (3 preview modes, storyboard_board, no Modal/GPU), clean resources, and 1 prompt", async () => {
    const init = await rpc("initialize", {
      protocolVersion: "2025-11-25",
      capabilities: {},
      clientInfo: { name: "vitest", version: "1.0.0" },
    });
    expect(init.res.status).toBe(200);

    const tools = await rpc("tools/list", {}, 2);
    expect(tools.res.status).toBe(200);
    const toolList = (tools.json?.result as {
      tools: Array<{
        name: string;
        annotations?: { readOnlyHint?: boolean; destructiveHint?: boolean };
        _meta?: { ui?: unknown };
        inputSchema?: { properties?: Record<string, { description?: string; enum?: string[]; default?: unknown }> };
      }>;
    }).tools;
    expect(toolList).toHaveLength(13);
    expect(toolList.every((t) => t.annotations?.readOnlyHint === true)).toBe(true);
    expect(toolList.every((t) => t.annotations?.destructiveHint === false)).toBe(true);
    expect(JSON.stringify(toolList).length).toBeLessThan(32_000);

    for (const tool of toolList) {
      const props = tool.inputSchema?.properties ?? {};
      expect(props.allow_budget_override, `${tool.name} should not have Modal budget override`).toBeUndefined();
      for (const [pname, pschema] of Object.entries(props)) {
        expect(pschema.description, `${tool.name}.${pname} missing description`).toBeTruthy();
      }
    }

    // No embedded UI iframes
    for (const toolName of ["preview_frames", "qc_and_publish"]) {
      expect(toolList.find((x) => x.name === toolName)?._meta?.ui).toBeUndefined();
    }

    // preview_frames: strictly 3 clean modes (lookdev, av_review, motion_burst)
    const previewProps = toolList.find((x) => x.name === "preview_frames")?.inputSchema?.properties;
    expect(previewProps?.mode?.enum).toEqual(["lookdev", "av_review", "motion_burst"]);
    expect(previewProps?.start_s?.description).toBeTruthy();
    expect(previewProps?.duration_s?.description).toBeTruthy();
    expect(previewProps?.sample_fps?.description).toBeTruthy();

    // timeline_otio: includes storyboard_board, lint_script, preflight
    const otioProps = toolList.find((x) => x.name === "timeline_otio")?.inputSchema?.properties;
    expect(otioProps?.action?.enum).toContain("storyboard_board");
    expect(otioProps?.action?.enum).toContain("lint_script");
    expect(otioProps?.action?.enum).toContain("preflight");

    // render_scenes: CPU-only Matrix with auto_assemble
    const renderProps = toolList.find((x) => x.name === "render_scenes")?.inputSchema?.properties;
    expect(renderProps?.gpu_tier).toBeUndefined();
    expect(renderProps?.auto_assemble?.description).toBeTruthy();

    // assemble_and_master: anti_banding_grain defaults to false for lossless -c:v copy fast-path
    const masterProps = toolList.find((x) => x.name === "assemble_and_master")?.inputSchema?.properties;
    expect(masterProps?.anti_banding_grain?.default).toBe(false);

    // Lean neutral Charter pointing to the single skill
    expect(STUDIO_CHARTER.length).toBeLessThan(1500);
    expect(STUDIO_CHARTER).toContain("oneall-studio/SKILL.md");

    const resources = await rpc("resources/list", {}, 3);
    const resList = (resources.json?.result as { resources: Array<{ uri: string }> }).resources;
    const uris = resList.map((r) => r.uri);
    expect(uris).toContain("studio://charter");
    expect(uris).toContain("studio://capabilities");
    expect(uris).toContain("studio://skill");
    expect(uris).toContain("studio://skills/oneall-studio");
    expect(uris).not.toContain("studio://quota");

    const prompts = await rpc("prompts/list", {}, 4);
    const promptList = (prompts.json?.result as { prompts: Array<{ name: string }> }).prompts;
    expect(promptList).toHaveLength(1);
    expect(promptList[0].name).toBe("make-video");

    const cap = await rpc("resources/read", { uri: "studio://capabilities" }, 5);
    const capText = (cap.json?.result as { contents: Array<{ text: string }> }).contents[0].text;
    expect(capText).toContain("remotion@4.0.550");
    expect(capText).toContain("maplibre-gl@6.23");
    expect(capText).toContain("timeline_master.md");
    expect(capText).toContain("storyboard_board");
  });

  it("reads single skill from R2 and formats inline images/audio + signed URLs on job_status", async () => {
    const bucket = (env as unknown as Env).MEDIA_BUCKET;
    await bucket.put("brain/skills/oneall-studio/SKILL.md", "# OneAll Studio v17\n5-step workflow.");

    const readSkill = await rpc(
      "tools/call",
      { name: "studio_knowledge", arguments: { action: "read", scope: "skills", path: "oneall-studio/SKILL.md" } },
      10,
    );
    const readText = (readSkill.json?.result as { content: Array<{ text?: string }> }).content[0].text ?? "";
    expect(readText).toContain("5-step workflow");

    await bucket.put(
      "jobs/gh-test-media/result.json",
      JSON.stringify({
        ok: true,
        status: "done",
        summary: "Rendered av_review",
        estimated_cost_usd: 0,
        media: [
          {
            r2_key: "outputs/_test_01/qc/av_review.jpg",
            mime_type: "image/jpeg",
            inline_base64: btoa("fake-jpg-bytes"),
            label: "av_review",
          },
          {
            mime_type: "audio/mpeg",
            inline_base64: btoa("fake-mp3-bytes"),
            label: "av_audio",
          },
        ],
      }),
    );

    const statusRes = await rpc("tools/call", { name: "job_status", arguments: { job_id: "gh-test-media", wait_seconds: 0 } }, 11);
    const result = statusRes.json?.result as {
      content: Array<{ type: string; mimeType?: string }>;
      structuredContent: { ok: boolean; media_urls: string[] };
    };
    expect(result.structuredContent.ok).toBe(true);
    expect(result.structuredContent.media_urls[0]).toContain("/media/");
    expect(result.content.some((c) => c.type === "image" && c.mimeType === "image/jpeg")).toBe(true);
    expect(result.content.some((c) => c.type === "audio" && c.mimeType === "audio/mpeg")).toBe(true);

    await bucket.delete("brain/skills/oneall-studio/SKILL.md");
    await bucket.delete("jobs/gh-test-media/result.json");
  });

  it("rejects base64 > 2.5 MiB on ingest_asset at the edge and issues signed R2 upload URLs", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const reqUrl = await rpc(
      "tools/call",
      { name: "ingest_asset", arguments: { project_id: "_test_01", source_type: "request_upload_url", filename: "clip.mp4" } },
      20,
    );
    expect(fetchSpy).not.toHaveBeenCalled();
    const reqStruct = (reqUrl.json?.result as {
      structuredContent: { ok: boolean; data: { upload_url: string; r2_upload_key: string } };
    }).structuredContent;
    expect(reqStruct.ok).toBe(true);
    expect(reqStruct.data.upload_url).toContain("/upload/");

    const bigB64 = "A".repeat(3_650_000);
    const res = await rpc(
      "tools/call",
      { name: "ingest_asset", arguments: { project_id: "_test_01", source_type: "base64", data: bigB64, filename: "huge.png" } },
      21,
    );
    expect(fetchSpy).not.toHaveBeenCalled();
    expect((res.json?.result as { isError?: boolean }).isError).toBe(true);

    const batchRes = await rpc(
      "tools/call",
      {
        name: "ingest_asset",
        arguments: {
          project_id: "_test_01",
          items: [
            { source_type: "base64", asset_kind: "image", data: "B".repeat(1_850_000), filename: "a.png" },
            { source_type: "base64", asset_kind: "image", data: "C".repeat(1_850_000), filename: "b.png" },
          ],
        },
      },
      22,
    );
    expect(fetchSpy).not.toHaveBeenCalled();
    expect((batchRes.json?.result as { isError?: boolean }).isError).toBe(true);
  });
});
