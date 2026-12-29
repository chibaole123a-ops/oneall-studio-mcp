import { env, exports } from "cloudflare:workers";
import { afterEach, describe, expect, it, vi } from "vitest";
import { callGitHubBackendTool, resolveRunnerTier } from "../src/github_backend";
import type { Env, StudioAuthProps } from "../src/types";

const BASE = "https://oneall-studio-mcp.chibaole123a.workers.dev";
const INTERNAL_SECRET = "test-internal-secret-only-for-vitest";
const selfFetch = (input: string, init?: RequestInit) =>
  (exports as unknown as { default: Fetcher }).default.fetch(input, init);
const AUTH: StudioAuthProps = { userId: "owner", role: "owner", authMethod: "bearer" };

function ghEnv(): Env {
  return {
    ...(env as unknown as Env),
    GITHUB_REPO: "chibaole123a-ops/oneall-studio-mcp",
    GITHUB_WORKFLOW_FILE: "studio-job.yml",
    GH_TOKEN: "test-gh-token-only-for-vitest",
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("GitHub Actions $0 backend & R2 direct tools", () => {
  it("lists R2 keys via GET /internal/r2-list with internal secret auth", async () => {
    const unauth = await selfFetch(`${BASE}/internal/r2-list?prefix=projects/`);
    expect(unauth.status).toBe(401);

    const bucket = (env as unknown as Env).MEDIA_BUCKET;
    await bucket.put("projects/_test_r2list/a.txt", "hello");
    const res = await selfFetch(`${BASE}/internal/r2-list?prefix=projects/_test_r2list/`, {
      headers: { "X-Studio-Internal-Secret": INTERNAL_SECRET },
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { ok: boolean; objects: Array<{ key: string; size: number }> };
    expect(body.ok).toBe(true);
    expect(body.objects.some((o) => o.key === "projects/_test_r2list/a.txt")).toBe(true);
    await bucket.delete("projects/_test_r2list/a.txt");
  });

  it("handles project_workspace CRUD, patch_text, timeline_otio lint_script, and list_voices directly on R2", async () => {
    const e = ghEnv();
    const pid = "_test_gh_ws";

    const created = await callGitHubBackendTool(e, "project_workspace", { action: "create", project_id: pid }, AUTH);
    expect(created.ok).toBe(true);
    expect(created.estimated_cost_usd).toBe(0);

    const written = await callGitHubBackendTool(
      e,
      "project_workspace",
      {
        action: "write_file",
        project_id: pid,
        path: "storyboard.md",
        content: "# Storyboard\n\n| # | Lời đọc | Ý đồ | Tư liệu |\n|---|---|---|---|\n| #1 | \"Hello world. This is a clean test.\" | Mở đầu | [ĐỒ HỌA] Globe |\n",
      },
      AUTH,
    );
    expect(written.ok).toBe(true);

    const patched = await callGitHubBackendTool(
      e,
      "project_workspace",
      {
        action: "patch_text",
        project_id: pid,
        path: "storyboard.md",
        old_text: "Hello world.",
        new_text: "Hello GitHub Actions.",
      },
      AUTH,
    );
    expect(patched.ok).toBe(true);

    const read = await callGitHubBackendTool(
      e,
      "project_workspace",
      { action: "read_file", project_id: pid, path: "storyboard.md" },
      AUTH,
    );
    expect(read.ok).toBe(true);
    expect(String((read.data as { content?: string })?.content)).toContain("Hello GitHub Actions.");

    const lint = await callGitHubBackendTool(
      e,
      "timeline_otio",
      { action: "lint_script", project_id: pid },
      AUTH,
    );
    expect(lint.ok).toBe(true);
    expect((lint.data as { spoken_words?: number })?.spoken_words).toBeGreaterThan(3);
    expect(String((lint.data as { spoken_readthrough?: string })?.spoken_readthrough)).toContain("Hello GitHub Actions");

    const voices = await callGitHubBackendTool(
      e,
      "audio_and_timing",
      { action: "list_voices" },
      AUTH,
    );
    expect(voices.ok).toBe(true);
    expect(voices.summary).toContain("vieneu");

    // Test batch_write, patch_file, relay_handoff, and studio_knowledge(append) directly on R2
    const bw = await callGitHubBackendTool(
      e,
      "project_workspace",
      { action: "batch_write", project_id: pid, files: [{ path: "meta.json", content: '{"a":1}' }] },
      AUTH,
    );
    expect(bw.ok).toBe(true);

    const pf = await callGitHubBackendTool(
      e,
      "project_workspace",
      { action: "patch_file", project_id: pid, path: "meta.json", patch: { b: 2 } },
      AUTH,
    );
    expect(pf.ok).toBe(true);

    const rh = await callGitHubBackendTool(
      e,
      "project_workspace",
      { action: "relay_handoff", project_id: pid, handoff_note: "Ready for AI #2" },
      AUTH,
    );
    expect(rh.ok).toBe(true);

    const appK = await callGitHubBackendTool(
      e,
      "studio_knowledge",
      { action: "append", scope: "skills", path: "_test_note.md", content: "line1\n" },
      AUTH,
    );
    expect(appK.ok).toBe(true);
    await e.MEDIA_BUCKET.delete("brain/skills/_test_note.md");

    // Test ingest_asset with AI preprocess routes to `media` tier (has rembg/onnxruntime)
    expect(resolveRunnerTier("ingest_asset", { preprocess: "none" })).toBe("light");
    expect(resolveRunnerTier("ingest_asset", { preprocess: "remove_bg_birefnet" })).toBe("media");
    expect(resolveRunnerTier("ingest_asset", { items: [{ preprocess: "vectorize_svg" }] })).toBe("media");

    const del = await callGitHubBackendTool(e, "project_workspace", { action: "delete", project_id: pid }, AUTH);
    expect(del.ok).toBe(true);
  });

  it("dispatches Remotion render_scenes to Matrix workflow, detects crashed runs, and resolves via job_status", async () => {
    const e = ghEnv();
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response(null, { status: 204 }));

    const queued = await callGitHubBackendTool(
      e,
      "render_scenes",
      { project_id: "_test_gh_render", resolution: "final_1080p", auto_assemble: true },
      AUTH,
    );
    expect(queued.ok).toBe(true);
    expect(queued.status).toBe("queued");
    expect(queued.job_id).toMatch(/^gh-/);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [calledUrl, calledInit] = fetchSpy.mock.calls[0];
    expect(String(calledUrl)).toContain("/actions/workflows/studio-render-matrix.yml/dispatches");
    const sentBody = JSON.parse(String(calledInit?.body)) as { ref: string; inputs: { job_id: string } };
    expect(sentBody.ref).toBe("main");
    expect(sentBody.inputs.job_id).toBe(queued.job_id);

    // Simulate crashed GitHub run before result.json lands
    await e.MEDIA_BUCKET.put(
      `jobs/${queued.job_id}/status.json`,
      JSON.stringify({ job_id: queued.job_id, status: "running", github_run_id: "99912345" }),
    );
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ status: "completed", conclusion: "failure", html_url: "https://github.com/test/run/99912345" }), { status: 200 }),
    );
    const crashed = await callGitHubBackendTool(
      e,
      "job_status",
      { job_id: queued.job_id, wait_seconds: 0 },
      AUTH,
    );
    expect(crashed.ok).toBe(false);
    expect(crashed.error_code).toBe("GITHUB_RUN_FAILED");

    // Simulate runner writing result.json to R2
    await e.MEDIA_BUCKET.put(
      `jobs/${queued.job_id}/result.json`,
      JSON.stringify({ ok: true, status: "done", summary: "Matrix rendered 1 scene.", estimated_cost_usd: 0 }),
    );
    const done = await callGitHubBackendTool(
      e,
      "job_status",
      { job_id: queued.job_id, wait_seconds: 0 },
      AUTH,
    );
    expect(done.ok).toBe(true);
    expect(done.status).toBe("done");
    expect(done.summary).toBe("Matrix rendered 1 scene.");

    await e.MEDIA_BUCKET.delete(`jobs/${queued.job_id}/request.json`);
    await e.MEDIA_BUCKET.delete(`jobs/${queued.job_id}/status.json`);
    await e.MEDIA_BUCKET.delete(`jobs/${queued.job_id}/result.json`);
  });
});
