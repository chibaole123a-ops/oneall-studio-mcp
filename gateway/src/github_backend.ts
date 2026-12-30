import type { Env, ModalMediaRef, ModalToolResponse, StudioAuthProps } from "./types";

const PROJECT_ID_RE = /^[A-Za-z0-9_][A-Za-z0-9_-]{1,63}$/;

const VOICE_PRESETS = {
  vieneu: {
    engine: "vieneu",
    default_voice: "Trúc Ly",
    description: "VieNeu-TTS v3 Turbo 48kHz ONNX (Vietnamese + native EN-VI code-switching). Prefer tier='recommended'.",
    presets: [
      { id: "Trúc Ly", lang: "vi", gender: "female", tier: "recommended", style: "northern_natural_default" },
      { id: "Hải Đăng", lang: "vi", gender: "male", tier: "recommended", style: "northern_modern_documentary" },
      { id: "Minh Đức", lang: "vi", gender: "male", tier: "recommended", style: "northern_calm_geopolitics_news" },
      { id: "Ngọc Huyền", lang: "vi", gender: "female", tier: "recommended", style: "northern_expressive_storyteller" },
      { id: "Mai Anh", lang: "vi", gender: "female", tier: "recommended", style: "northern_crisp_vox_news" },
      { id: "Minh Triết", lang: "vi", gender: "male", tier: "recommended", style: "southern_modern_explainer" },
      { id: "Thùy Dung", lang: "vi", gender: "female", tier: "recommended", style: "southern_bright_editorial" },
      { id: "Thái Sơn", lang: "vi", gender: "male", tier: "recommended", style: "southern_warm_storytelling" },
      { id: "Quang Sơn", lang: "vi", gender: "male", tier: "recommended", style: "central_natural" },
      { id: "Ngọc Trân", lang: "vi", gender: "female", tier: "recommended", style: "central_natural" },
      { id: "Thiện Minh", lang: "vi", gender: "male", tier: "specialty", style: "slow_audiobook" },
      { id: "Thiền Tâm Đức", lang: "vi", gender: "male", tier: "specialty", style: "solemn_philosophy" },
      { id: "Adam bựa", lang: "vi", gender: "male", tier: "specialty", style: "comedy_meme_only" },
    ],
  },
  kokoro: {
    engine: "kokoro",
    description: "Kokoro-ONNX 82M multilingual (EN, JA, ZH, FR, ES, HI, IT, PT).",
    presets: [
      { id: "af_heart", lang: "en-us", gender: "female", style: "warm_natural" },
      { id: "af_bella", lang: "en-us", gender: "female", style: "expressive_narrator" },
      { id: "am_michael", lang: "en-us", gender: "male", style: "documentary_deep" },
      { id: "am_adam", lang: "en-us", gender: "male", style: "clear_explainer" },
      { id: "bf_emma", lang: "en-gb", gender: "female", style: "british_editorial" },
      { id: "bm_george", lang: "en-gb", gender: "male", style: "british_documentary" },
    ],
  },
};

function utcNow(): string {
  return new Date().toISOString();
}

function sleepMs(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function sanitizeProjectId(raw: unknown): string {
  const pid = String(raw ?? "").trim();
  if (!pid || !PROJECT_ID_RE.test(pid) || pid.includes("..")) {
    throw new Error(`Invalid project_id: ${pid}`);
  }
  return pid;
}

function sanitizeRelPath(raw: unknown): string {
  const cleaned = String(raw ?? "").replace(/\\/g, "/").replace(/^\/+/, "").trim();
  if (!cleaned || cleaned.split("/").includes("..")) {
    throw new Error(`Invalid relative path: ${raw}`);
  }
  return cleaned;
}

function guessContentType(relPath: string): string {
  const lower = relPath.toLowerCase();
  if (lower.endsWith(".json") || lower.endsWith(".otio")) return "application/json";
  if (lower.endsWith(".md")) return "text/markdown; charset=utf-8";
  if (lower.endsWith(".html")) return "text/html; charset=utf-8";
  if (lower.endsWith(".svg")) return "image/svg+xml";
  if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) return "image/jpeg";
  if (lower.endsWith(".png")) return "image/png";
  if (lower.endsWith(".webp")) return "image/webp";
  return "text/plain; charset=utf-8";
}

async function listR2Prefix(bucket: R2Bucket, prefix: string): Promise<R2Object[]> {
  const out: R2Object[] = [];
  let cursor: string | undefined;
  for (let i = 0; i < 20; i += 1) {
    const res = await bucket.list({ prefix, cursor, limit: 500 });
    out.push(...res.objects);
    if (!res.truncated) break;
    cursor = res.cursor;
  }
  return out;
}

async function readR2Text(bucket: R2Bucket, key: string): Promise<string | null> {
  const obj = await bucket.get(key);
  if (!obj) return null;
  return obj.text();
}

async function readR2Json<T = Record<string, unknown>>(bucket: R2Bucket, key: string): Promise<T | null> {
  const txt = await readR2Text(bucket, key);
  if (txt === null) return null;
  try {
    return JSON.parse(txt) as T;
  } catch {
    return null;
  }
}

async function writeR2Text(
  bucket: R2Bucket,
  key: string,
  text: string,
  contentType = "text/plain; charset=utf-8",
): Promise<void> {
  await bucket.put(key, text, { httpMetadata: { contentType } });
}

function arrayBufferToBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

function sliceLines(text: string, startLine?: number, endLine?: number): {
  content: string;
  total_lines: number;
  start_line: number;
  end_line: number;
  truncated: boolean;
} {
  const lines = text.split(/\r?\n/);
  const total = lines.length;
  const s = Math.max(1, Math.min(total || 1, Number(startLine) || 1));
  const e = endLine ? Math.max(s, Math.min(total, Number(endLine))) : total;
  return {
    content: lines.slice(s - 1, e).join("\n"),
    total_lines: total,
    start_line: s,
    end_line: e,
    truncated: e < total,
  };
}

// ---------------------------------------------------------------------------
// Direct Worker + R2 Handlers (< 200ms, 0 GitHub Actions minutes)
// ---------------------------------------------------------------------------

export async function fetchGitHubResource(env: Env, name: string): Promise<{ ok: boolean; text: string }> {
  if (name === "skills") {
    const txt = await readR2Text(env.MEDIA_BUCKET, "brain/skills/index.json");
    return { ok: true, text: txt ?? JSON.stringify({ skills: [] }) };
  }
  if (name === "providers") {
    const txt = await readR2Text(env.MEDIA_BUCKET, "brain/providers.json");
    return { ok: true, text: txt ?? JSON.stringify({ mode: "free_only" }) };
  }
  return { ok: false, text: JSON.stringify({ ok: false, resource: name, error: "Unknown resource" }) };
}

async function handleStudioKnowledgeR2(env: Env, args: Record<string, unknown>): Promise<ModalToolResponse> {
  const action = String(args.action ?? "list");
  const scope = String(args.scope ?? "skills").trim();
  const rawPath = String(args.path ?? "").trim();

  const scopePrefix = (s: string): string => {
    if (s === "skills") return "brain/skills/";
    if (s === "primitives" || s === "library") return "brain/library/";
    if (s === "providers") return "brain/providers.json";
    return `brain/${sanitizeRelPath(s)}/`;
  };

  if (action === "list") {
    const prefix = scope === "all" ? "brain/" : scopePrefix(scope);
    const objs = await listR2Prefix(env.MEDIA_BUCKET, prefix);
    const items = objs
      .filter((o) => !o.key.startsWith("brain/cache/"))
      .map((o) => ({
        path: o.key.slice("brain/".length),
        size_bytes: o.size,
      }));
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Listed ${items.length} file(s) in studio knowledge (${scope}).`,
      data: { scope, count: items.length, files: items.slice(0, 120) },
    };
  }

  if (action === "read") {
    let key: string;
    if (scope === "providers" && !rawPath) {
      key = "brain/providers.json";
    } else if (rawPath.startsWith("skills/") || rawPath.startsWith("library/") || rawPath === "providers.json") {
      key = `brain/${sanitizeRelPath(rawPath)}`;
    } else if (scope === "primitives") {
      key = `brain/library/primitives/${sanitizeRelPath(rawPath || "index.json")}`;
    } else {
      key = `${scopePrefix(scope)}${sanitizeRelPath(rawPath || "index.json")}`;
    }
    const text = await readR2Text(env.MEDIA_BUCKET, key);
    if (text === null) {
      return {
        ok: false,
        status: "failed",
        error_code: "NOT_FOUND",
        summary: `Knowledge file not found in R2: ${key}`,
      };
    }
    const sliced = sliceLines(
      text,
      typeof args.start_line === "number" ? args.start_line : undefined,
      typeof args.end_line === "number" ? args.end_line : undefined,
    );
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Read ${key} (lines ${sliced.start_line}-${sliced.end_line}/${sliced.total_lines}).`,
      data: { path: key.slice("brain/".length), ...sliced },
    };
  }

  if (action === "write" || action === "append") {
    const content = String(args.content ?? "");
    const key =
      scope === "providers" && !rawPath
        ? "brain/providers.json"
        : `${scopePrefix(scope)}${sanitizeRelPath(rawPath)}`;
    const finalContent =
      action === "append" ? `${(await readR2Text(env.MEDIA_BUCKET, key)) ?? ""}${content}` : content;
    await writeR2Text(env.MEDIA_BUCKET, key, finalContent, guessContentType(key));
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `${action === "append" ? "Appended to" : "Saved"} knowledge file ${key.slice("brain/".length)} (${finalContent.length} chars).`,
      data: { path: key.slice("brain/".length), size_bytes: finalContent.length },
    };
  }

  if (action === "delete") {
    const key = `${scopePrefix(scope)}${sanitizeRelPath(rawPath)}`;
    await env.MEDIA_BUCKET.delete(key);
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Deleted ${key.slice("brain/".length)}.`,
    };
  }

  return { ok: false, status: "failed", summary: `Unknown studio_knowledge action: ${action}` };
}

async function buildLiveDashboardR2(
  bucket: R2Bucket,
  projectId: string,
  objs: R2Object[],
): Promise<Record<string, unknown>> {
  const prefix = `projects/${projectId}/`;
  const rels = new Set(objs.map((o) => o.key.slice(prefix.length)));

  const assetFiles = [...rels].filter((r) => r.startsWith("assets/") && r !== "assets/manifest.json");
  const tsxFiles = [...rels].filter((r) => r.startsWith("scenes_src/") && r.endsWith(".tsx"));
  const renderedClips = [...rels].filter((r) => r.startsWith("scenes_cache/") && r.endsWith(".mp4"));
  const qcImages = [...rels].filter((r) => r.startsWith("qc_reports/") && r.endsWith(".jpg"));

  const hasVoice =
    rels.has("audio/voice_enhanced.wav") || rels.has("audio/voice_raw.wav") || rels.has("audio/narration.wav");
  const hasMasterMix = rels.has("audio/master_mix.wav");
  const hasFinal = rels.has("final.mp4");
  const hasThumb = rels.has("thumbnail.jpg") || rels.has("thumbnail_clean.jpg");

  let wordCount = 0;
  let narrationDurS = 0;
  if (rels.has("audio/word_timestamps.json")) {
    const wt = await readR2Json<{ words?: Array<{ end?: number }> }>(bucket, `${prefix}audio/word_timestamps.json`);
    const words = Array.isArray(wt?.words) ? wt.words : [];
    wordCount = words.length;
    for (const w of words) {
      const endVal = Number(w?.end ?? 0);
      if (endVal > narrationDurS) narrationDurS = endVal;
    }
    narrationDurS = Math.round(narrationDurS * 100) / 100;
  }

  let sceneCount = 0;
  let sbDurationS = 0;
  const enginesSet = new Set<string>();
  if (rels.has("storyboard.json")) {
    const sb = await readR2Json<{ scenes?: Array<{ duration_s?: number; visual?: { engine?: string } }> }>(
      bucket,
      `${prefix}storyboard.json`,
    );
    const scenes = Array.isArray(sb?.scenes) ? sb.scenes : [];
    sceneCount = scenes.length;
    for (const s of scenes) {
      sbDurationS += Math.max(0, Number(s?.duration_s ?? 0));
      enginesSet.add(String(s?.visual?.engine ?? "remotion"));
    }
    sbDurationS = Math.round(sbDurationS * 100) / 100;
  }

  let auditPassed: boolean | null = null;
  let auditLufs: number | null = null;
  if (rels.has("qc_reports/audit.json")) {
    const au = await readR2Json<{ passed?: boolean; integrated_lufs?: number }>(bucket, `${prefix}qc_reports/audit.json`);
    if (au) {
      auditPassed = Boolean(au.passed);
      auditLufs = typeof au.integrated_lufs === "number" ? au.integrated_lufs : null;
    }
  }

  let stage = "empty";
  let suggestedNext = "Read oneall-studio/SKILL.md; gather fresh verified facts & real media first, then direct and build freely.";
  const hasStoryboardMd = rels.has("storyboard.md");
  const hasTimelineMasterMd = rels.has("timeline_master.md");
  if (hasFinal && hasThumb && auditPassed !== null) {
    stage = "published_or_audited";
    suggestedNext = "qc_and_publish(action='publish') if not published yet.";
  } else if (hasFinal) {
    stage = "mastered";
    suggestedNext = "Call qc_and_publish(action='audit') then action='publish'.";
  } else if (renderedClips.length > 0) {
    stage = "rendered";
    suggestedNext = "Call assemble_and_master to package final.mp4.";
  } else if (tsxFiles.length > 0) {
    stage = "scenes_ready";
    suggestedNext = "Mix audio (mix_master_audio), inspect frames (lookdev/av_review/motion_burst), preflight, then render_scenes.";
  } else if (hasTimelineMasterMd || rels.has("scenes_src/_cues.ts") || hasVoice) {
    stage = "clock_locked";
    suggestedNext = "Time spine is ready (_cues.ts / timeline_master.md); craft scenes and audio freely.";
  } else if (hasStoryboardMd || rels.has("script.md") || assetFiles.length > 0) {
    stage = "drafting";
    suggestedNext = "Continue curating assets, locking voice/music clock, or drafting scenes freely.";
  }

  return {
    stage,
    suggested_next: suggestedNext,
    storyboard_md: hasStoryboardMd,
    timeline_master_md: hasTimelineMasterMd,
    script_md: rels.has("script.md"),
    research_md: rels.has("research.md"),
    assets_count: assetFiles.length,
    has_assets_ts: rels.has("scenes_src/_assets.ts"),
    master_clock: {
      has_voice: hasVoice,
      word_count: wordCount,
      narration_duration_s: narrationDurS,
      has_cues_ts: rels.has("scenes_src/_cues.ts"),
      has_timeline_master_md: hasTimelineMasterMd,
      has_master_mix: hasMasterMix,
    },
    timeline: {
      has_storyboard: rels.has("storyboard.json"),
      scene_count: sceneCount,
      duration_s: sbDurationS,
      engines: [...enginesSet].sort(),
      has_choreography: rels.has("choreography.json"),
    },
    build_and_review: {
      tsx_count: tsxFiles.length,
      qc_previews: qcImages.slice(0, 12),
      rendered_clips: renderedClips.length,
    },
    delivery: {
      has_final_mp4: hasFinal,
      has_thumbnail: hasThumb,
      audit_passed: auditPassed,
      audit_lufs: auditLufs,
    },
  };
}

async function handleProjectWorkspaceR2(
  env: Env,
  args: Record<string, unknown>,
  authCtx: StudioAuthProps,
): Promise<ModalToolResponse> {
  const action = String(args.action ?? "status");
  const serverDateUtc = utcNow();

  if (action === "list_projects") {
    const objs = await listR2Prefix(env.MEDIA_BUCKET, "projects/");
    const pidSet = new Set<string>();
    for (const o of objs) {
      const rest = o.key.slice("projects/".length);
      const slash = rest.indexOf("/");
      if (slash > 0) pidSet.add(rest.slice(0, slash));
    }
    const projects = [...pidSet].sort();
    const recentDna = (await readR2Json<unknown[]>(env.MEDIA_BUCKET, "projects/_recent_dna.json")) ?? [];
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Found ${projects.length} project(s) on R2 (GitHub Actions backend).`,
      data: { server_date_utc: serverDateUtc, projects, recent_dna: recentDna },
    };
  }

  let projectId: string;
  try {
    projectId = sanitizeProjectId(args.project_id);
  } catch (err) {
    return {
      ok: false,
      status: "failed",
      error_code: "INVALID_PROJECT_ID",
      summary: err instanceof Error ? err.message : String(err),
    };
  }
  const prefix = `projects/${projectId}/`;

  if (action === "create") {
    const existing = await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, `${prefix}project_state.json`);
    const state = existing ?? {
      project_id: projectId,
      created_at: serverDateUtc,
      updated_at: serverDateUtc,
      compute_backend: "github_actions",
      handoff_note: String(args.handoff_note ?? ""),
      job_ids: [],
    };
    if (args.handoff_note !== undefined) state.handoff_note = String(args.handoff_note);
    state.updated_at = serverDateUtc;
    await writeR2Text(env.MEDIA_BUCKET, `${prefix}project_state.json`, JSON.stringify(state, null, 2), "application/json");
    const objs = await listR2Prefix(env.MEDIA_BUCKET, prefix);
    const dashboard = await buildLiveDashboardR2(env.MEDIA_BUCKET, projectId, objs);
    const recentDna = (await readR2Json<unknown[]>(env.MEDIA_BUCKET, "projects/_recent_dna.json")) ?? [];
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `${existing ? "Opened existing" : "Created"} project \`${projectId}\` (GitHub Actions $0 backend).`,
      data: {
        project_id: projectId,
        server_date_utc: serverDateUtc,
        compute_backend: "github_actions",
        dashboard,
        recent_dna: recentDna,
      },
    };
  }

  if (action === "open" || action === "status") {
    const state = await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, `${prefix}project_state.json`);
    const objs = await listR2Prefix(env.MEDIA_BUCKET, prefix);
    if (!state && objs.length === 0) {
      return {
        ok: false,
        status: "failed",
        error_code: "PROJECT_NOT_FOUND",
        summary: `Project \`${projectId}\` not found in R2. Call project_workspace(action="create", project_id="${projectId}").`,
      };
    }
    const dashboard = await buildLiveDashboardR2(env.MEDIA_BUCKET, projectId, objs);
    const files = objs.map((o) => o.key.slice(prefix.length)).sort();
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Project \`${projectId}\` | stage=${dashboard.stage} | files=${files.length} (GitHub Actions $0 backend).`,
      data: {
        project_id: projectId,
        server_date_utc: serverDateUtc,
        compute_backend: "github_actions",
        state: state ?? { project_id: projectId },
        dashboard,
        file_count: files.length,
        files: files.slice(0, 60),
      },
    };
  }

  if (action === "list_files") {
    const sub = args.path ? `${sanitizeRelPath(args.path).replace(/\/+$/, "")}/` : "";
    const objs = await listR2Prefix(env.MEDIA_BUCKET, `${prefix}${sub}`);
    const files = objs.map((o) => ({ path: o.key.slice(prefix.length), size_bytes: o.size }));
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Listed ${files.length} file(s) in \`${projectId}\`.`,
      data: { project_id: projectId, count: files.length, files: files.slice(0, 200) },
    };
  }

  if (action === "read_file") {
    const rel = sanitizeRelPath(args.path);
    const text = await readR2Text(env.MEDIA_BUCKET, `${prefix}${rel}`);
    if (text === null) {
      return { ok: false, status: "failed", error_code: "NOT_FOUND", summary: `File not found: ${rel}` };
    }
    const sliced = sliceLines(
      text,
      typeof args.start_line === "number" ? args.start_line : undefined,
      typeof args.end_line === "number" ? args.end_line : undefined,
    );
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Read ${rel} (lines ${sliced.start_line}-${sliced.end_line}/${sliced.total_lines}).`,
      data: { project_id: projectId, path: rel, ...sliced },
    };
  }

  if (action === "write_file") {
    const rel = sanitizeRelPath(args.path);
    const content = String(args.content ?? "");
    await writeR2Text(env.MEDIA_BUCKET, `${prefix}${rel}`, content, guessContentType(rel));
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Wrote ${rel} (${content.length} chars) to R2.`,
      data: { project_id: projectId, path: rel, size_bytes: content.length },
    };
  }

  if (action === "batch_write") {
    const rawFiles = Array.isArray(args.files) ? args.files : [];
    if (rawFiles.length === 0 || rawFiles.length > 30) {
      return { ok: false, status: "failed", summary: "batch_write requires 1..30 files." };
    }
    const written: Array<{ path: string; size_bytes: number }> = [];
    for (const item of rawFiles) {
      if (!item || typeof item !== "object") continue;
      const f = item as Record<string, unknown>;
      const rel = sanitizeRelPath(f.path);
      const content = String(f.content ?? "");
      await writeR2Text(env.MEDIA_BUCKET, `${prefix}${rel}`, content, guessContentType(rel));
      written.push({ path: rel, size_bytes: content.length });
    }
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Batch wrote ${written.length} file(s) to R2.`,
      data: { project_id: projectId, count: written.length, files: written },
    };
  }

  if (action === "patch_file") {
    const rel = sanitizeRelPath(args.path);
    const key = `${prefix}${rel}`;
    const existing = (await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, key)) ?? {};
    const patch = args.patch && typeof args.patch === "object" ? (args.patch as Record<string, unknown>) : {};
    const merged = { ...existing, ...patch };
    const serialized = JSON.stringify(merged, null, 2);
    await writeR2Text(env.MEDIA_BUCKET, key, serialized, "application/json");
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Patched JSON ${rel} (${Object.keys(patch).length} key(s) merged).`,
      data: { project_id: projectId, path: rel, keys_updated: Object.keys(patch) },
    };
  }

  if (action === "relay_handoff") {
    const stateKey = `${prefix}project_state.json`;
    const state = (await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, stateKey)) ?? {
      project_id: projectId,
      created_at: serverDateUtc,
    };
    state.handoff_note = String(args.handoff_note ?? "");
    state.updated_at = serverDateUtc;
    await writeR2Text(env.MEDIA_BUCKET, stateKey, JSON.stringify(state, null, 2), "application/json");
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Saved relay_handoff note for \`${projectId}\`.`,
      data: { project_id: projectId, handoff_note: state.handoff_note, updated_at: serverDateUtc },
    };
  }

  if (action === "patch_text") {
    const rel = sanitizeRelPath(args.path);
    const key = `${prefix}${rel}`;
    const original = await readR2Text(env.MEDIA_BUCKET, key);
    if (original === null) {
      return { ok: false, status: "failed", error_code: "NOT_FOUND", summary: `Cannot patch missing file: ${rel}` };
    }
    const edits: Array<{ old_text: string; new_text: string }> = [];
    if (Array.isArray(args.edits) && args.edits.length > 0) {
      for (const e of args.edits) {
        if (e && typeof e === "object") {
          const obj = e as Record<string, unknown>;
          edits.push({
            old_text: String(obj.target ?? obj.old_text ?? ""),
            new_text: String(obj.replacement ?? obj.new_text ?? ""),
          });
        }
      }
    } else {
      edits.push({
        old_text: String(args.target ?? args.old_text ?? ""),
        new_text: String(args.replacement ?? args.new_text ?? ""),
      });
    }
    let updated = original;
    for (let i = 0; i < edits.length; i += 1) {
      const { old_text: oldText, new_text: newText } = edits[i];
      if (!oldText) {
        return { ok: false, status: "failed", summary: `Edit #${i + 1} has empty old_text.` };
      }
      const firstIdx = updated.indexOf(oldText);
      if (firstIdx < 0) {
        return { ok: false, status: "failed", error_code: "PATCH_NOT_FOUND", summary: `old_text not found in ${rel} (edit #${i + 1}).` };
      }
      if (updated.indexOf(oldText, firstIdx + oldText.length) >= 0 && !args.replace_all) {
        return {
          ok: false,
          status: "failed",
          error_code: "PATCH_AMBIGUOUS",
          summary: `old_text matches multiple locations in ${rel} (edit #${i + 1}); add surrounding context.`,
        };
      }
      updated = args.replace_all ? updated.split(oldText).join(newText) : updated.replace(oldText, newText);
    }
    await writeR2Text(env.MEDIA_BUCKET, key, updated, guessContentType(rel));
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Patched ${rel} (${edits.length} edit(s), ${updated.length} chars).`,
      data: { project_id: projectId, path: rel, edits_applied: edits.length, size_bytes: updated.length },
    };
  }

  if (action === "delete") {
    const objs = await listR2Prefix(env.MEDIA_BUCKET, prefix);
    for (const o of objs) {
      await env.MEDIA_BUCKET.delete(o.key);
    }
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Deleted project \`${projectId}\` (${objs.length} objects removed from R2).`,
      data: { project_id: projectId, deleted_count: objs.length },
    };
  }

  if (action === "trace_report") {
    const raw = await readR2Text(env.MEDIA_BUCKET, `${prefix}run_trace.jsonl`);
    const lines = raw ? raw.split(/\r?\n/).filter((l) => l.trim()) : [];
    const events = lines.map((l) => {
      try {
        return JSON.parse(l) as Record<string, unknown>;
      } catch {
        return { raw: l };
      }
    });
    const totalCost = events.reduce((acc, e) => acc + Number(e.estimated_cost_usd ?? 0), 0);
    const totalDur = events.reduce((acc, e) => acc + Number(e.duration_s ?? 0), 0);
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Trace report for \`${projectId}\`: ${events.length} events, ${totalDur.toFixed(1)}s, $${totalCost.toFixed(4)} (GitHub Actions $0).`,
      data: {
        project_id: projectId,
        event_count: events.length,
        total_duration_s: Math.round(totalDur * 100) / 100,
        total_cost_usd: Math.round(totalCost * 10000) / 10000,
        events: events.slice(-40),
      },
    };
  }

  if (action === "inspect_image_grid") {
    const rawSpec = String(args.path ?? "assets").trim();
    // Fast-path: serve pre-generated Asset Board page 1 directly from R2 in < 200ms!
    if (/^assets(?::all)?(?:#1)?$/i.test(rawSpec)) {
      const boardKey = `${prefix}qc_reports/asset_board.jpg`;
      const boardObj = await env.MEDIA_BUCKET.get(boardKey);
      if (boardObj) {
        const buf = await boardObj.arrayBuffer();
        const media: ModalMediaRef[] = [
          {
            r2_key: boardKey,
            mime_type: "image/jpeg",
            label: "asset_board_all_p1.jpg",
            ...(buf.byteLength <= 490 * 1024 ? { inline_base64: arrayBufferToBase64(buf) } : {}),
          },
        ];
        const manifest = await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, `${prefix}assets/manifest.json`);
        return {
          ok: true,
          status: "done",
          estimated_cost_usd: 0,
          summary: `Loaded cached Asset Board for \`${projectId}\` from R2 (<200ms).`,
          media,
          data: { project_id: projectId, path: rawSpec, cached: true, manifest },
        };
      }
    }
    // Cache miss or filtered bin -> dispatch to GitHub Actions light tier
    return dispatchGitHubJob(env, "project_workspace", args, authCtx, "light", true);
  }

  return dispatchGitHubJob(env, "project_workspace", args, authCtx, "light", true);
}

function extractSpokenReadthrough(scriptMd: string): {
  spoken_readthrough: string;
  spoken_words: number;
  avg_sentence_words: number;
} {
  const lines = scriptMd.split(/\r?\n/);
  const spokenParts: string[] = [];
  let voColIdx = 1;
  for (const raw of lines) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || line.startsWith("---") || line.startsWith(">")) continue;
    if (line.startsWith("|") && line.endsWith("|")) {
      const cols = line.split("|").map((c) => c.trim()).filter(Boolean);
      if (cols.length >= 2 && /^(shot|beat|#|scene|cảnh|stt|time|id)$/i.test(cols[0])) {
        const foundIdx = cols.findIndex((c) => /(lời|thoại|vo|spoken|narration|audio)/i.test(c));
        voColIdx = foundIdx >= 1 ? foundIdx : (cols.length >= 4 ? 1 : cols.length - 1);
        continue;
      }
      if (cols.length >= 2 && !/^[-:\s]+$/.test(cols[0])) {
        const voCol = cols[voColIdx] ?? cols[1] ?? "";
        const cleaned = voCol.replace(/\*\*/g, "").replace(/^["'“”]|["'“”]$/g, "").trim();
        if (cleaned && !/^(\(silent|\[(?:không\s*lời|khong\s*loi|silent|sfx|clip\s*gốc|clip\s*goc|nhạc|music)\]|none|—|-|n\/a)/i.test(cleaned)) {
          spokenParts.push(cleaned);
        }
      }
      continue;
    }
    const voMatch = /^(?:\*\*)?(?:vo|voiceover|narration|spoken|lời đọc|thoại)(?:\*\*)?\s*:\s*(.+)$/i.exec(line);
    if (voMatch) {
      const cleaned = voMatch[1].replace(/\*\*/g, "").replace(/^["'“”]|["'“”]$/g, "").trim();
      if (cleaned) spokenParts.push(cleaned);
    }
  }
  const readthrough = spokenParts.join(" ").replace(/\s+/g, " ").trim();
  const words = readthrough ? readthrough.split(/\s+/).filter(Boolean) : [];
  const sentences = readthrough
    ? readthrough.split(/[.!?…]+/).map((s) => s.trim()).filter(Boolean)
    : [];
  const avg = sentences.length ? Math.round((words.length / sentences.length) * 10) / 10 : 0;
  return {
    spoken_readthrough: readthrough,
    spoken_words: words.length,
    avg_sentence_words: avg,
  };
}

async function handleTimelineOtioR2(
  env: Env,
  args: Record<string, unknown>,
  authCtx: StudioAuthProps,
): Promise<ModalToolResponse> {
  const action = String(args.action ?? "validate");
  if (action === "preflight") {
    return dispatchGitHubJob(env, "timeline_otio", args, authCtx, "visual", true);
  }
  if (action === "storyboard_board" || action === "overview" || action === "compile_score") {
    return dispatchGitHubJob(env, "timeline_otio", args, authCtx, "light", true);
  }

  let projectId: string;
  try {
    projectId = sanitizeProjectId(args.project_id);
  } catch (err) {
    return { ok: false, status: "failed", summary: err instanceof Error ? err.message : String(err) };
  }
  const prefix = `projects/${projectId}/`;

  if (action === "lint_script") {
    const scriptMd =
      (await readR2Text(env.MEDIA_BUCKET, `${prefix}storyboard.md`)) ??
      (await readR2Text(env.MEDIA_BUCKET, `${prefix}script.md`)) ??
      "";
    const sb =
      (args.storyboard as Record<string, unknown> | undefined) ??
      (await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, `${prefix}storyboard.json`)) ??
      {};
    const mirror = extractSpokenReadthrough(scriptMd);
    const errors: string[] = [];
    const warnings: string[] = [];
    const scenes = Array.isArray(sb.scenes) ? sb.scenes : [];
    if (sb && Object.keys(sb).length > 0 && scenes.length === 0) {
      errors.push("storyboard.json exists but scenes[] is empty.");
    }
    return {
      ok: errors.length === 0,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Gate 1 lint passed=${errors.length === 0} (${errors.length} errors, ${warnings.length} warnings, ${mirror.spoken_words} spoken words).`,
      data: {
        passed: errors.length === 0,
        errors,
        warnings,
        ...(mirror.spoken_words > 0 ? mirror : { spoken_words: 0 }),
      },
    };
  }

  if (action === "build" || action === "apply_jl_cut") {
    let sb = args.storyboard as Record<string, unknown> | undefined;
    if (sb) {
      await writeR2Text(env.MEDIA_BUCKET, `${prefix}storyboard.json`, JSON.stringify(sb, null, 2), "application/json");
    } else {
      sb = (await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, `${prefix}storyboard.json`)) ?? {};
    }
    const scenes = Array.isArray(sb.scenes) ? (sb.scenes as Array<Record<string, unknown>>) : [];
    const fps = Number(sb.fps ?? 30) || 30;
    const totalDur = scenes.reduce((acc, s) => acc + Math.max(0.1, Number(s.duration_s ?? 3)), 0);
    const otio = {
      OTIO_SCHEMA: "Timeline.1",
      name: projectId,
      metadata: { fps, jl_cut_seconds: Number(args.jl_cut_seconds ?? 0.4), total_duration_s: Math.round(totalDur * 100) / 100 },
      tracks: {
        OTIO_SCHEMA: "Stack.1",
        name: "tracks",
        children: [
          {
            OTIO_SCHEMA: "Track.1",
            name: "Video",
            kind: "Video",
            children: scenes.map((s, idx) => ({
              OTIO_SCHEMA: "Clip.1",
              name: String(s.id ?? `scene_${idx + 1}`),
              source_range: {
                OTIO_SCHEMA: "TimeRange.1",
                start_time: { OTIO_SCHEMA: "RationalTime.1", value: 0, rate: fps },
                duration: { OTIO_SCHEMA: "RationalTime.1", value: Math.round(Number(s.duration_s ?? 3) * fps), rate: fps },
              },
            })),
          },
        ],
      },
    };
    await writeR2Text(env.MEDIA_BUCKET, `${prefix}timeline.otio`, JSON.stringify(otio, null, 2), "application/json");
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: `Built timeline.otio (${scenes.length} scene(s), ${totalDur.toFixed(2)}s @ ${fps}fps).`,
      data: { project_id: projectId, scene_count: scenes.length, duration_s: Math.round(totalDur * 100) / 100, fps },
    };
  }

  if (action === "validate") {
    const sb = await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, `${prefix}storyboard.json`);
    const otio = await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, `${prefix}timeline.otio`);
    const scenes = Array.isArray(sb?.scenes) ? sb.scenes : [];
    const ok = Boolean(sb && scenes.length > 0);
    return {
      ok,
      status: "done",
      estimated_cost_usd: 0,
      summary: ok
        ? `Timeline valid (${scenes.length} scene(s), otio=${Boolean(otio)}).`
        : "storyboard.json missing or has 0 scenes.",
      data: { project_id: projectId, has_storyboard: Boolean(sb), has_otio: Boolean(otio), scene_count: scenes.length },
    };
  }

  return { ok: false, status: "failed", summary: `Unknown timeline_otio action: ${action}` };
}

// ---------------------------------------------------------------------------
// GitHub Actions Job Dispatch & Polling ($0 Free Tier, 3-Tier Split Cache)
// ---------------------------------------------------------------------------

export function resolveRunnerTier(toolName: string, args: Record<string, unknown>): "light" | "media" | "visual" {
  if (toolName === "preview_frames") return "visual";
  if (toolName === "render_scenes") {
    return String(args.engine ?? "remotion") === "d2_svg" ? "media" : "visual";
  }
  if (toolName === "timeline_otio" && String(args.action ?? "") === "preflight") return "visual";
  if (toolName === "research_and_trends" && String(args.action ?? "") === "capture_webpage") return "visual";
  if (toolName === "exec_compute") {
    return String(args.tier ?? "media") === "visual" ? "visual" : "media";
  }
  if (toolName === "ingest_asset") {
    const topPre = String(args.preprocess ?? "none").toLowerCase();
    const itemsPre = Array.isArray(args.items)
      ? args.items.some((it) => it && typeof it === "object" && String((it as Record<string, unknown>).preprocess ?? "none").toLowerCase() !== "none")
      : false;
    if (topPre !== "none" || itemsPre) return "media";
    return "light";
  }
  if (toolName === "audio_and_timing") return "media";
  return "light";
}

async function pollJobResultR2(
  env: Env,
  jobId: string,
  waitSeconds: number,
): Promise<ModalToolResponse | null> {
  const resultKey = `jobs/${jobId}/result.json`;
  const maxWaitMs = Math.max(0, Math.min(25, waitSeconds)) * 1000;
  const deadline = Date.now() + maxWaitMs;

  while (true) {
    const res = await readR2Json<ModalToolResponse>(env.MEDIA_BUCKET, resultKey);
    if (res) {
      res.job_id = jobId;
      res.estimated_cost_usd = 0;
      return res;
    }
    if (Date.now() >= deadline) return null;
    await sleepMs(2000);
  }
}

async function checkGitHubRunCrash(
  env: Env,
  statusObj: Record<string, unknown>,
): Promise<{ crashed: boolean; conclusion?: string; html_url?: string }> {
  const ghToken = env.GH_TOKEN;
  const runId = String(statusObj.github_run_id ?? "").trim();
  if (!ghToken || !runId || !/^\d+$/.test(runId)) return { crashed: false };
  const repo = env.GITHUB_REPO || "chibaole123a-ops/oneall-studio-mcp";
  try {
    const res = await fetch(`https://api.github.com/repos/${repo}/actions/runs/${runId}`, {
      headers: {
        Authorization: `Bearer ${ghToken}`,
        Accept: "application/vnd.github+json",
        "User-Agent": "OneAllStudio-Worker/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
      },
    });
    if (!res.ok) return { crashed: false };
    const run = (await res.json()) as { status?: string; conclusion?: string; html_url?: string };
    if (
      run.status === "completed" &&
      run.conclusion &&
      ["failure", "cancelled", "timed_out", "startup_failure"].includes(run.conclusion)
    ) {
      return { crashed: true, conclusion: run.conclusion, html_url: run.html_url };
    }
  } catch {
    // Ignore transient GitHub API lookup errors.
  }
  return { crashed: false };
}

async function handleJobStatusR2(env: Env, args: Record<string, unknown>): Promise<ModalToolResponse> {
  const jobId = String(args.job_id ?? "").trim();
  if (!jobId) {
    return { ok: false, status: "failed", summary: "job_status requires `job_id`." };
  }
  const waitS = Math.max(0, Math.min(25, Number(args.wait_seconds ?? 20)));
  const completed = await pollJobResultR2(env, jobId, waitS);
  if (completed) return completed;

  const statusObj = await readR2Json<Record<string, unknown>>(env.MEDIA_BUCKET, `jobs/${jobId}/status.json`);
  if (!statusObj) {
    return {
      ok: false,
      status: "failed",
      job_id: jobId,
      error_code: "JOB_NOT_FOUND",
      summary: `Job \`${jobId}\` not found in R2.`,
    };
  }
  const st = String(statusObj.status ?? "running");
  if (st === "failed") {
    return {
      ok: false,
      status: "failed",
      job_id: jobId,
      estimated_cost_usd: 0,
      summary: String(statusObj.summary ?? statusObj.error ?? `Job \`${jobId}\` failed on GitHub Actions.`),
      data: statusObj,
    };
  }
  const crash = await checkGitHubRunCrash(env, statusObj);
  if (crash.crashed) {
    // Re-check R2 once in case result.json landed just before completion
    const lateResult = await readR2Json<ModalToolResponse>(env.MEDIA_BUCKET, `jobs/${jobId}/result.json`);
    if (lateResult) {
      lateResult.job_id = jobId;
      lateResult.estimated_cost_usd = 0;
      return lateResult;
    }
    return {
      ok: false,
      status: "failed",
      job_id: jobId,
      error_code: "GITHUB_RUN_FAILED",
      estimated_cost_usd: 0,
      summary: `GitHub Actions run ended with '${crash.conclusion}' before writing result.json.`,
      next_step_hint: crash.html_url ? `Inspect run logs at ${crash.html_url}` : "Inspect GitHub Actions workflow logs.",
      data: { ...statusObj, conclusion: crash.conclusion, github_run_url: crash.html_url ?? statusObj.github_run_url },
    };
  }
  return {
    ok: true,
    status: st === "queued" ? "queued" : "running",
    job_id: jobId,
    estimated_cost_usd: 0,
    summary: `Job \`${jobId}\` (${statusObj.tool ?? "compute"}) is ${st}${statusObj.phase ? ` (${statusObj.phase})` : ""} on GitHub Actions.`,
    next_step_hint: "Call job_status again with wait_seconds=25.",
    data: statusObj,
  };
}

async function dispatchGitHubJob(
  env: Env,
  toolName: string,
  args: Record<string, unknown>,
  authCtx: StudioAuthProps,
  tier: "light" | "media" | "visual",
  waitBriefly: boolean,
  workflowOverride?: string,
): Promise<ModalToolResponse> {
  const ghToken = env.GH_TOKEN;
  const repo = env.GITHUB_REPO || "chibaole123a-ops/oneall-studio-mcp";
  const workflowFile = workflowOverride || env.GITHUB_WORKFLOW_FILE || "studio-job.yml";
  const isMatrixWorkflow = workflowFile === "studio-render-matrix.yml";

  if (!ghToken) {
    return {
      ok: false,
      status: "failed",
      error_code: "MISSING_GH_TOKEN",
      summary: "GH_TOKEN secret is not configured on Cloudflare Worker for GitHub Actions backend.",
    };
  }

  const jobId = `gh-${Date.now().toString(36)}-${crypto.randomUUID().slice(0, 8)}`;
  const projectId = String(args.project_id ?? "");
  const createdAt = utcNow();

  await writeR2Text(
    env.MEDIA_BUCKET,
    `jobs/${jobId}/request.json`,
    JSON.stringify({
      job_id: jobId,
      tool: toolName,
      args,
      project_id: projectId,
      tier,
      workflow: workflowFile,
      caller: { user_id: authCtx.userId, auth_method: authCtx.authMethod },
      created_at: createdAt,
    }),
    "application/json",
  );
  await writeR2Text(
    env.MEDIA_BUCKET,
    `jobs/${jobId}/status.json`,
    JSON.stringify({
      job_id: jobId,
      tool: toolName,
      project_id: projectId,
      tier,
      workflow: workflowFile,
      status: "queued",
      created_at: createdAt,
      updated_at: createdAt,
    }),
    "application/json",
  );

  const dispatchUrl = `https://api.github.com/repos/${repo}/actions/workflows/${encodeURIComponent(workflowFile)}/dispatches`;
  const inputs: Record<string, string> = isMatrixWorkflow ? { job_id: jobId } : { job_id: jobId, tier };
  const ghRes = await fetch(dispatchUrl, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${ghToken}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "OneAllStudio-Worker/1.0",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      ref: "main",
      inputs,
    }),
  });

  if (!ghRes.ok) {
    const errText = (await ghRes.text()).slice(0, 400);
    await writeR2Text(
      env.MEDIA_BUCKET,
      `jobs/${jobId}/status.json`,
      JSON.stringify({ job_id: jobId, status: "failed", error: `GitHub API ${ghRes.status}: ${errText}`, updated_at: utcNow() }),
      "application/json",
    );
    return {
      ok: false,
      status: "failed",
      job_id: jobId,
      error_code: `GITHUB_DISPATCH_${ghRes.status}`,
      summary: `GitHub Actions dispatch failed (HTTP ${ghRes.status}): ${errText}`,
      next_step_hint: `Verify GH_TOKEN has Actions write scope and ${workflowFile} exists on branch main.`,
    };
  }

  if (waitBriefly) {
    const quickRes = await pollJobResultR2(env, jobId, 16);
    if (quickRes) return quickRes;
  }

  return {
    ok: true,
    status: "queued",
    job_id: jobId,
    estimated_cost_usd: 0,
    summary: isMatrixWorkflow
      ? `Queued parallel Matrix render_scenes on GitHub Actions (up to 18 parallel runners, $0, job_id=\`${jobId}\`).`
      : `Queued ${toolName} on GitHub Actions (tier=${tier}, $0, job_id=\`${jobId}\`).`,
    next_step_hint: `Poll job_status(job_id="${jobId}", wait_seconds=25) until done.`,
    data: {
      job_id: jobId,
      tier,
      workflow: workflowFile,
      compute_backend: isMatrixWorkflow ? "github_actions_matrix" : "github_actions",
    },
  };
}

export async function callGitHubBackendTool(
  env: Env,
  toolName: string,
  args: Record<string, unknown>,
  authCtx: StudioAuthProps,
): Promise<ModalToolResponse> {
  if (toolName === "studio_knowledge") {
    return handleStudioKnowledgeR2(env, args);
  }
  if (toolName === "project_workspace") {
    return handleProjectWorkspaceR2(env, args, authCtx);
  }
  if (toolName === "timeline_otio") {
    return handleTimelineOtioR2(env, args, authCtx);
  }
  if (toolName === "job_status") {
    return handleJobStatusR2(env, args);
  }
  if (toolName === "audio_and_timing" && String(args.action ?? "") === "list_voices") {
    return {
      ok: true,
      status: "done",
      estimated_cost_usd: 0,
      summary: "Available torch-free TTS voices: vieneu (VN/EN-VI) and kokoro (multilingual).",
      next_step_hint: "Use engine='vieneu' for Vietnamese/EN-VI or engine='kokoro' for pure EN/JA/ZH/FR/ES/HI/IT/PT.",
      data: { voices: VOICE_PRESETS },
    };
  }

  const tier = resolveRunnerTier(toolName, args);
  const useMatrix =
    toolName === "render_scenes" && String(args.engine ?? "remotion") === "remotion";
  const waitBriefly =
    toolName === "research_and_trends" ||
    toolName === "fetch_or_call_media" ||
    toolName === "ingest_asset" ||
    toolName === "qc_and_publish";

  return dispatchGitHubJob(
    env,
    toolName,
    args,
    authCtx,
    tier,
    waitBriefly,
    useMatrix ? "studio-render-matrix.yml" : undefined,
  );
}
