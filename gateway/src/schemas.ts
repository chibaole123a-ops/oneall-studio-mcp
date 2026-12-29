import { z } from "zod";

const SAFE_ZONE_ENUM = z.enum([
  "universal_9x16",
  "tiktok_9x16",
  "reels_9x16",
  "shorts_9x16",
  "clean_9x16",
  "youtube_16x9",
  "cinema_21x9",
  "square_1x1",
  "portrait_4x5",
]);

const DELIVERY_PROFILE_ENUM = z.enum([
  "social_9x16",
  "youtube_1080p",
  "youtube_4k",
  "cinema_21x9",
  "broadcast_ebu",
  "square_1x1",
  "portrait_4x5",
]);

const ORIENTATION_ENUM = z.enum(["landscape", "portrait", "square", "any"]);

const PREPROCESS_ENUM = z.enum([
  "none",
  "remove_bg_birefnet",
  "depth_map_3d",
  "vectorize_svg",
  "auto_reframe_9x16",
  "denoise_deepfilternet",
]);

const ASSET_KIND_ENUM = z.enum(["image", "svg", "video", "audio", "font", "model_3d", "other"]);

const TTS_SEGMENT_SCHEMA = z.object({
  type: z.enum(["speech", "clip_pause"]).optional().describe("'speech' (default) or 'clip_pause' silence."),
  speaker: z.string().optional().describe("Speaker label for word timestamps/captions."),
  text: z.string().optional().describe("Spoken text (English stays native on VieNeu)."),
  display_text: z.string().optional().describe("Clean subtitle text (e.g. '2021', '9,6 tỷ USD')."),
  engine: z.enum(["vieneu", "kokoro"]).optional().describe("Per-segment TTS engine override."),
  voice: z.string().optional().describe("Per-segment voice preset ID."),
  speed: z.number().min(0.5).max(2.0).optional().describe("Speech speed multiplier (0.5..2.0)."),
  duration_s: z.number().min(0).max(120).optional().describe("Silence duration for clip_pause (0..120s)."),
  pause_after_s: z.number().min(0).max(5).optional().describe("Deliberate pause after speech (0..5s)."),
  ref_audio_path: z.string().optional().describe("Project-relative 3-5s reference audio for voice cloning."),
  ref_text: z.string().optional().describe("Exact transcript of ref_audio_path."),
});

const INGEST_ITEM_SCHEMA = z.object({
  source_type: z.enum(["base64", "url", "r2_upload_key"]).describe("Source type."),
  asset_kind: ASSET_KIND_ENUM.default("image").describe("Asset kind ('model_3d' for .glb/.gltf, 'svg' for vectors)."),
  data: z.string().describe("HTTPS URL, 'uploads/...' R2 key, or base64 (<= 2.5 MiB)."),
  filename: z.string().describe("Target filename inside assets/ or character_bank/."),
  preprocess: PREPROCESS_ENUM.default("none").describe("Optional post-ingest preprocessing."),
  save_to_character_bank: z.boolean().default(false).describe("Save to character_bank/ instead of assets/."),
  section_start_s: z.number().min(0).optional().describe("Clip trim start seconds."),
  section_end_s: z.number().min(0).optional().describe("Clip trim end seconds (span <= 180s)."),
  note: z.string().max(400).optional().describe("Visual note & usable timecode saved to Media Bin."),
});

const SILENCE_WINDOW_SCHEMA = z.object({
  start_s: z.number().min(0).describe("Silence window start (s)."),
  end_s: z.number().min(0).describe("Silence window end (s)."),
  fade_ms: z.number().min(20).max(500).optional().describe("Fade ramp ms (default 90)."),
});

const MUSIC_SEGMENT_SCHEMA = z.object({
  path: z.string().describe("Project-relative audio path or 'library:...'."),
  start_s: z.number().min(0).describe("Timeline start (s)."),
  end_s: z.number().min(0).describe("Timeline end (s)."),
  music_offset_s: z.number().min(0).optional().describe("Source seek offset (s)."),
  volume: z.number().min(0.02).max(1.5).optional().describe("Relative volume."),
  target_gap_db: z.number().min(0).max(36).optional().describe("Dialogue-to-music dB gap under speech."),
  gain_db: z.number().min(-24).max(12).optional().describe("Explicit dB trim."),
  fade_s: z.number().min(0).max(10).optional().describe("Fade-in/out duration (s)."),
});

const SFX_EVENT_SCHEMA = z.object({
  path: z.string().optional().describe("Project-relative or 'library:' SFX path."),
  synth: z.string().optional().describe("Procedural SFX kind ('whoosh_air','sub_drop','boom','tick','chime')."),
  start_s: z.number().min(0).describe("Cue start (s)."),
  duration_s: z.number().min(0.03).max(10).optional().describe("Synth duration (s)."),
  pitch_scale: z.number().min(0.5).max(2.0).optional().describe("Synth pitch multiplier."),
  brightness: z.number().min(0).max(1).optional().describe("Synth brightness (0..1)."),
  gain_db: z.number().min(-36).max(6).optional().describe("Cue gain dB (default -18 for synth)."),
  volume: z.number().min(0.05).max(1.5).optional().describe("Linear volume fallback."),
  reverb: z.number().min(0).max(1).optional().describe("Synth room tail (0..1)."),
  seed: z.number().int().optional().describe("Deterministic RNG seed."),
});

export const StandardToolOutputSchema = z.object({
  ok: z.boolean(),
  summary: z.string(),
  status: z.enum(["done", "queued", "running", "failed"]).optional(),
  job_id: z.string().optional(),
  next_step_hint: z.string().optional(),
  estimated_cost_usd: z.number().optional(),
  media_urls: z.array(z.string()).optional(),
  data: z.record(z.string(), z.unknown()).optional(),
});

export interface ToolSpec {
  name: string;
  title: string;
  description: string;
  annotations: {
    readOnlyHint: boolean;
    idempotentHint: boolean;
    destructiveHint: boolean;
    openWorldHint: boolean;
  };
  inputSchema: z.ZodObject<z.ZodRawShape>;
}

export const TOOL_SPECS: readonly ToolSpec[] = [
  {
    name: "studio_knowledge",
    title: "Studio Knowledge",
    description:
      "Read/update the studio skill (`scope='skills', path='oneall-studio/SKILL.md'`), shared assets (`library`: LUTs, SFX, NASA Earth textures, @primitives index), or external API registry (`providers`).",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: false },
    inputSchema: z.object({
      action: z.enum(["list", "read", "write", "append"]).describe("Knowledge operation."),
      scope: z.enum(["skills", "library", "providers"]).describe("Target domain."),
      path: z.string().optional().describe("Relative path within scope."),
      content: z.string().optional().describe("UTF-8 content for write/append."),
    }),
  },
  {
    name: "project_workspace",
    title: "Project Workspace",
    description:
      "Cloud project filesystem on R2: create/open/status (Live Dashboard + server_date_utc), list_projects, list_files, paginated read_file, write_file, batch_write (<=30 files), patch_file, atomic patch_text, inspect_image_grid (`assets`, `storyboard`, or `assets/<file>` 0..1 UV grid), relay_handoff, trace_report, delete.",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: false },
    inputSchema: z.object({
      action: z
        .enum([
          "create",
          "open",
          "status",
          "list_projects",
          "list_files",
          "read_file",
          "write_file",
          "batch_write",
          "patch_file",
          "patch_text",
          "inspect_image_grid",
          "relay_handoff",
          "trace_report",
          "delete",
        ])
        .describe("Workspace operation."),
      project_id: z.string().optional().describe("Project slug ([A-Za-z0-9_-])."),
      path: z.string().optional().describe("Project-relative path, or 'assets' / 'storyboard' for visual boards."),
      crop_uv: z.array(z.number().min(0).max(1)).length(4).optional().describe("[u0,v0,u1,v1] sub-region for inspect_image_grid."),
      content: z.string().optional().describe("UTF-8 content for write_file."),
      start_line: z.number().int().min(1).optional().describe("1-indexed start line for read_file."),
      end_line: z.number().int().min(1).optional().describe("1-indexed inclusive end line for read_file."),
      edits: z
        .array(
          z.object({
            target: z.string().describe("Exact text to find."),
            replacement: z.string().describe("Replacement text."),
          }),
        )
        .max(30)
        .optional()
        .describe("Atomic search/replace edits for patch_text."),
      files: z
        .array(
          z.object({
            path: z.string().describe("Relative file path."),
            content: z.string().describe("UTF-8 content."),
          }),
        )
        .max(30)
        .optional()
        .describe("Up to 30 files for atomic batch_write."),
      patch: z.record(z.string(), z.unknown()).optional().describe("JSON keys merged in patch_file."),
      brief: z.record(z.string(), z.unknown()).optional().describe("Initial brief JSON for create."),
      handoff_note: z.string().optional().describe("Note saved in relay_handoff."),
    }),
  },
  {
    name: "ingest_asset",
    title: "Ingest Asset",
    description:
      "Import media (`image`/`video`/`audio`/`model_3d`/`svg`), base64 (<=2.5 MiB), R2 keys, or batch <=8 `items` + optional `note` & preprocessing -> `assets/manifest.json` & `scenes_src/_assets.ts`.",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: true },
    inputSchema: z.object({
      project_id: z.string().describe("Target project ID."),
      source_type: z.enum(["base64", "url", "r2_upload_key", "request_upload_url"]).optional().describe("Single-item source type; omit for batch items."),
      asset_kind: ASSET_KIND_ENUM.default("image").describe("Asset kind ('model_3d' for .glb/.gltf, 'svg' for vectors)."),
      data: z.string().optional().describe("HTTPS URL, R2 upload key, or base64 (<= 2.5 MiB)."),
      filename: z.string().optional().describe("Target filename inside assets/ or character_bank/."),
      preprocess: PREPROCESS_ENUM.default("none").describe("Optional post-ingest preprocessing."),
      save_to_character_bank: z.boolean().default(false).describe("Save under character_bank/ instead of assets/."),
      section_start_s: z.number().min(0).optional().describe("Clip trim start (s)."),
      section_end_s: z.number().min(0).optional().describe("Clip trim end (s, span <= 180s)."),
      note: z.string().max(400).optional().describe("Visual note & usable timecode saved to Media Bin."),
      items: z.array(INGEST_ITEM_SCHEMA).max(8).optional().describe("Batch up to 8 assets in parallel."),
    }),
  },
  {
    name: "research_and_trends",
    title: "Research & Trends",
    description:
      "Search latest news/web/trends (`web_research`), extract press text & original photos (`find_real_media`), capture 2x webpage screenshots with text bboxes (`capture_webpage`), inspect video clip frames (`inspect_video`), compute maritime GeoJSON (`sea_route`), or inspect YouTube (`yt_transcript`, `yt_metadata`, `deconstruct_video`).",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: true },
    inputSchema: z.object({
      action: z
        .enum([
          "web_research",
          "find_real_media",
          "capture_webpage",
          "inspect_video",
          "sea_route",
          "yt_transcript",
          "yt_metadata",
          "deconstruct_video",
        ])
        .describe("Research or capture action."),
      url: z.string().optional().describe("Public webpage/article or YouTube/video URL."),
      urls: z.array(z.string()).max(4).optional().describe("Up to 4 article URLs for parallel find_real_media."),
      query: z.string().optional().describe("Search query for web_research or find_real_media."),
      mode: z.enum(["web", "news", "trends"]).optional().describe("web_research mode."),
      geo: z.string().optional().describe("2-letter region code (e.g. 'VN', 'US')."),
      category: z.string().optional().describe("Optional topic filter for web_research."),
      media_type: z.enum(["image", "video"]).optional().describe("Media type for find_real_media query."),
      lang: z.string().optional().describe("Language code (e.g. 'vi', 'en')."),
      max_results: z.number().int().min(1).max(20).optional().describe("Max results (1..20, default 8)."),
      size: z.string().optional().describe("Optional image size hint (e.g. 'Large')."),
      time: z.string().optional().describe("Recency filter: 'd', 'w', 'm', 'y'."),
      include_article_text: z.boolean().optional().describe("Include article excerpt & date on find_real_media."),
      viewport: z.enum(["desktop", "mobile"]).optional().describe("capture_webpage viewport (2x DPR)."),
      full_page: z.boolean().optional().describe("Capture full scrollable height."),
      focus_text: z.string().optional().describe("Text snippet to scroll to and measure focus_bbox."),
      focus_texts: z.array(z.string()).max(6).optional().describe("Up to 6 text snippets for focus_bboxes."),
      hide_overlays: z.boolean().optional().describe("Hide sticky cookie/modal banners (default true)."),
      orientation: ORIENTATION_ENUM.optional().describe("Preferred framing orientation."),
      video_path: z.string().optional().describe("Project-relative video path for inspect_video."),
      origin: z.array(z.number()).length(2).optional().describe("sea_route origin [lon, lat]."),
      destination: z.array(z.number()).length(2).optional().describe("sea_route destination [lon, lat]."),
      restrictions: z.array(z.string()).optional().describe("Choke points to avoid (e.g. ['suez','panama'])."),
      units: z.enum(["km", "naut", "mi"]).optional().describe("Distance unit for sea_route."),
      filename: z.string().optional().describe("Output filename under assets/."),
      project_id: z.string().optional().describe("Target project ID (required for capture_webpage)."),
    }),
  },
  {
    name: "fetch_or_call_media",
    title: "Fetch or Call Media",
    description:
      "Search free public/CC media (`stock_video`, `stock_image`, `model_3d`, `vector_svg`, `music`, `sfx` incl. Freesound foley) or invoke external `providers.json` APIs (`provider_api`).",
    annotations: { readOnlyHint: true, idempotentHint: false, destructiveHint: false, openWorldHint: true },
    inputSchema: z.object({
      project_id: z.string().describe("Target project ID."),
      kind: z.enum(["stock_video", "stock_image", "model_3d", "vector_svg", "sfx", "music", "provider_api"]).describe("Media category."),
      query: z.string().describe("Search query (English yields broadest hits)."),
      provider: z.string().optional().describe("Optional explicit provider ('pexels','pixabay','smithsonian','nasa_3d','polyhaven','freesound','openverse','wikimedia')."),
      count: z.number().int().min(1).max(10).default(3).describe("Candidate count (1..10)."),
      orientation: ORIENTATION_ENUM.optional().describe("Preferred orientation."),
      instrumental_only: z.boolean().default(true).describe("Filter out vocal music tracks."),
      visual_preview: z.boolean().default(true).describe("Attach numbered candidates_grid.jpg."),
    }),
  },
  {
    name: "audio_and_timing",
    title: "Audio & Timing",
    description:
      "Audio & time-spine engine: `list_voices`, VieNeu/Kokoro TTS, `align_whisper` (monotonic 0-overlap), `detect_beats_and_drops` (auto-writes `timeline_master.md` + `scenes_src/_cues.ts`), `denoise_and_enhance`, `cut_silences`, `lip_sync_visemes`, `synth_sfx`, and `mix_master_audio` (`audio/master_mix.wav` + `audio_chart.jpg`).",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: false },
    inputSchema: z.object({
      project_id: z.string().describe("Target project ID."),
      action: z
        .enum([
          "full_audio_pipeline",
          "tts",
          "list_voices",
          "denoise_and_enhance",
          "cut_silences",
          "align_whisper",
          "detect_beats_and_drops",
          "lip_sync_visemes",
          "synth_sfx",
          "mix_master_audio",
        ])
        .describe("Audio operation."),
      engine: z.enum(["vieneu", "kokoro"]).optional().describe("TTS engine ('vieneu' EN-VI or 'kokoro')."),
      voice: z.string().optional().describe("Voice preset ID or SFX kind for synth_sfx."),
      script: z.string().optional().describe("Single-narrator script."),
      display_script: z.string().optional().describe("Optional display script for rare 3rd-language words."),
      segments: z.array(TTS_SEGMENT_SCHEMA).optional().describe("Multi-segment / clip_pause speech list."),
      ref_audio_path: z.string().optional().describe("Project-relative 3-5s reference audio for VieNeu cloning."),
      ref_text: z.string().optional().describe("Transcript of ref_audio_path."),
      speed: z.number().min(0.5).max(2.0).optional().describe("Speech speed multiplier (0.5..2.0)."),
      lang: z.string().optional().describe("Language hint (e.g. 'vi', 'en-us')."),
      audio_path: z.string().optional().describe("Project-relative audio/mp4 path."),
      whisper_model: z.string().optional().describe("faster-whisper model (default 'small')."),
      return_audio_preview: z.boolean().optional().describe("Attach inline MP3 preview (<= 150 KB)."),
      preview_start_s: z.number().min(0).optional().describe("Start offset (s) for inline audio preview."),
      target_duration_s: z.number().min(1).max(1800).optional().describe("Target duration (s) for music best_start_s."),
      duration_s: z.number().min(0.03).max(10).optional().describe("Synth SFX duration (s)."),
      pitch_scale: z.number().min(0.5).max(2.0).optional().describe("Synth SFX pitch multiplier."),
      brightness: z.number().min(0).max(1).optional().describe("Synth SFX brightness (0..1)."),
      reverb: z.number().min(0).max(1).optional().describe("Synth SFX room tail (0..1)."),
      delivery_profile: DELIVERY_PROFILE_ENUM.optional().describe("Loudness delivery profile for mix_master_audio."),
      target_lufs: z.number().min(-30).max(-8).optional().describe("LUFS override for mix_master_audio."),
      music_balance_mode: z.enum(["underscore", "balanced", "cinematic", "music_lead"]).optional().describe("Dialogue-to-music balance preset."),
      music_target_gap_db: z.number().min(0).max(36).optional().describe("Exact dialogue-to-music dB gap."),
      silence_windows: z.array(SILENCE_WINDOW_SCHEMA).optional().describe("Silence windows dipping music/room tone."),
      music_segments: z.array(MUSIC_SEGMENT_SCHEMA).optional().describe("Multi-act music segments."),
      sfx_events: z.array(SFX_EVENT_SCHEMA).optional().describe("Foley/synth SFX events placed at exact timeline seconds."),
      music_start_s: z.number().min(0).optional().describe("Music seek offset (s)."),
      music_fade_out_s: z.number().min(0).max(15).optional().describe("End music fade-out (s)."),
      seamless_loop: z.boolean().optional().describe("Loop-friendly tail handling."),
    }),
  },
  {
    name: "exec_compute",
    title: "Exec Compute",
    description:
      "Open shell/Python/FFmpeg/Node escape hatch in the project directory (`media`, `visual`, or `sandbox` with `install_packages` for Manim, Matplotlib, Cairo, etc.).",
    annotations: { readOnlyHint: true, idempotentHint: false, destructiveHint: false, openWorldHint: true },
    inputSchema: z.object({
      project_id: z.string().describe("Target project ID (working dir)."),
      tier: z.enum(["media", "visual", "sandbox"]).default("media").describe("Runner environment tier."),
      command: z.string().optional().describe("Shell command to run."),
      script: z.string().optional().describe("Inline Python script to run."),
      install_packages: z.array(z.string()).optional().describe("Extra Python packages to install before running."),
      block_network: z.boolean().default(false).describe("Disable outbound network."),
      timeout_s: z.number().int().min(30).max(300).optional().describe("Timeout (30..300s)."),
    }),
  },
  {
    name: "timeline_otio",
    title: "Storyboard, Timeline & Preflight",
    description:
      "`storyboard_board` (sequential #1..#N visual wall from storyboard.md), `lint_script` (spoken_readthrough mirror), `overview` (4-track timeline_map.jpg), `build`/`validate`/`apply_jl_cut`/`compile_score`, and `preflight` (TypeScript + staticFile + captions check).",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: false },
    inputSchema: z.object({
      project_id: z.string().describe("Target project ID."),
      action: z
        .enum(["storyboard_board", "lint_script", "preflight", "overview", "build", "validate", "apply_jl_cut", "compile_score"])
        .describe("Storyboard/timeline operation."),
      page: z.number().int().min(1).optional().describe("Page number for storyboard_board (9 scenes/page)."),
      choreography: z.record(z.string(), z.unknown()).optional().describe("Inline choreography.json override."),
      storyboard: z.record(z.string(), z.unknown()).optional().describe("Inline storyboard.json override."),
      jl_cut_seconds: z.number().min(0.1).max(2.0).optional().describe("J/L-cut overlap lead (0.1..2.0s)."),
    }),
  },
  {
    name: "preview_frames",
    title: "Preview Frames",
    description:
      "Visual playhead & frame inspection (3 focused modes): `lookdev` (720p single component/scene), `av_review` (full timeline or zoomed `start_s`/`duration_s`/`sample_fps` window with waveform/dB + optional MP3), and `motion_burst` (consecutive frames at `timestamp_s` for transition/motion smoothness).",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: false },
    inputSchema: z.object({
      project_id: z.string().describe("Target project ID."),
      scene_ids: z.array(z.string()).optional().describe("Optional scene ID subset."),
      mode: z
        .enum(["lookdev", "av_review", "motion_burst"])
        .default("av_review")
        .describe("Preview mode: 'lookdev', 'av_review' (default), or 'motion_burst'."),
      include_xray: z.boolean().optional().describe("Attach saliency/composition heatmap."),
      dom_audit: z.boolean().optional().describe("Run DOM overlap, Safe Zone, and contrast probe."),
      target_file: z.string().optional().describe("Relative scenes_src/ file for lookdev."),
      lookdev_frames: z.array(z.number().int().min(0)).max(3).optional().describe("1..3 frame indices for lookdev."),
      timestamp_s: z.number().min(0).optional().describe("Start timestamp (s) for motion_burst."),
      start_s: z.number().min(0).optional().describe("Window start (s) for zoomed av_review."),
      duration_s: z.number().min(1).max(180).optional().describe("Window duration (s) for zoomed av_review (1..180s)."),
      sample_fps: z.number().min(0.25).max(6).optional().describe("Sampling rate (0.25..6 FPS) for zoomed av_review."),
      include_audio: z.boolean().default(false).describe("Attach window MP3 AudioContent (<=150 KB) on av_review."),
      step_frames: z.number().int().min(1).max(15).optional().describe("Frame spacing for motion_burst (default 4)."),
      sample_count: z.number().int().min(3).max(16).optional().describe("Frame count (3..16; up to 16 on av_review, 4..12 on motion_burst)."),
      anchor_grid: z.boolean().default(false).describe("Overlay coordinate grid & Safe Zone box."),
      grid_size: z.enum(["4x4", "6x6"]).default("4x4").describe("Grid density when anchor_grid=true."),
      platform_safe_zone: SAFE_ZONE_ENUM.optional().describe("Platform Safe Zone preset (auto-inferred if omitted)."),
      resolution: z.enum(["540p", "720p"]).default("540p").describe("Preview resolution."),
    }),
  },
  {
    name: "render_scenes",
    title: "Render Scenes",
    description:
      "Render scenes in parallel on GitHub Actions 12-way CPU Matrix (`remotion`, `ffmpeg`, `playwright`, `d2_svg`, or `sandbox`) into `scenes_cache/`. Pass `auto_assemble=true` to chain `assemble_and_master` + `audit` immediately on the finalize runner.",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: false },
    inputSchema: z.object({
      project_id: z.string().describe("Target project ID."),
      scene_ids: z.union([z.literal("all"), z.array(z.string())]).default("all").describe("'all' or scene ID list."),
      engine: z.enum(["remotion", "playwright", "d2_svg", "ffmpeg", "sandbox"]).default("remotion").describe("Render engine."),
      resolution: z.enum(["draft_480p", "final_1080p", "4k"]).default("final_1080p").describe("Render resolution."),
      force: z.boolean().default(false).describe("Bypass SHA-256 scene cache."),
      auto_assemble: z.boolean().default(false).describe("Chain assemble_and_master + audit right after render."),
    }),
  },
  {
    name: "assemble_and_master",
    title: "Assemble & Master",
    description:
      "Concatenate `scenes_cache/` clips and mux with `audio/master_mix.wav` (lossless `-c:v copy` fast-path when clean CRF-16 without LUT/ASS/grain), optional `.cube` LUT & ASS captions -> `final.mp4`, `preview.mp4`, `thumbnail_clean.jpg`.",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: false },
    inputSchema: z.object({
      project_id: z.string().describe("Target project ID."),
      delivery_profile: DELIVERY_PROFILE_ENUM.optional().describe("Export delivery profile (auto-inferred if omitted)."),
      fps: z.union([z.literal(24), z.literal(25), z.literal(30), z.literal(60)]).optional().describe("Output FPS override."),
      anti_banding_grain: z.boolean().default(false).describe("Add temporal dither grain (default false to enable lossless -c:v copy fast-path)."),
      lut_name: z.string().optional().describe("Optional .cube LUT in assets/ or /library/luts/."),
      lut_strength: z.number().min(0).max(1).default(0.5).describe("LUT blend strength (0..1)."),
      target_lufs: z.number().min(-30).max(-8).optional().describe("Integrated loudness override (LUFS)."),
      burn_captions: z.boolean().optional().describe("Burn ASS subtitles (auto: false when native <SyncedCaptions> is detected)."),
      caption_style: z.enum(["clean_box", "minimal_cinema", "editorial_light", "editorial_dark", "word_highlight", "none"]).default("word_highlight").describe("ASS subtitle preset."),
      custom_captions: z
        .array(
          z.object({
            start_s: z.number().describe("Start (s)."),
            end_s: z.number().describe("End (s)."),
            text: z.string().describe("Subtitle text."),
            speaker: z.string().optional().describe("Speaker label."),
          }),
        )
        .optional()
        .describe("Manual captions overriding Whisper."),
      music_segments: z.array(MUSIC_SEGMENT_SCHEMA).optional().describe("Multi-act music segments."),
      music_balance_mode: z.enum(["underscore", "balanced", "cinematic", "music_lead"]).default("underscore").describe("Dialogue-to-music balance preset."),
      music_target_gap_db: z.number().min(0).max(36).optional().describe("Exact dialogue-to-music dB gap."),
      silence_windows: z.array(SILENCE_WINDOW_SCHEMA).optional().describe("Silence windows dipping music/room tone."),
      sfx_events: z.array(SFX_EVENT_SCHEMA).optional().describe("Foley/synth SFX cues."),
      music_start_s: z.number().min(0).optional().describe("Music seek offset (s)."),
      music_fade_out_s: z.number().min(0).max(15).optional().describe("End music fade-out (s)."),
      seamless_loop: z.boolean().default(false).describe("Loop-friendly tail handling."),
      auto_pad_xfade: z.boolean().default(true).describe("Auto-pad xfade durations."),
      safe_zone: SAFE_ZONE_ENUM.optional().describe("Safe Zone preset for ASS captions."),
      auto_audit: z.boolean().default(true).describe("Run audit right after mastering."),
      thumbnail_time_s: z.number().min(0).optional().describe("Timestamp (s) for pre-caption thumbnail_clean.jpg."),
    }),
  },
  {
    name: "qc_and_publish",
    title: "QC & Publish",
    description:
      "`audit` inspects physical integrity of `final.mp4` (`contact_sheet.jpg`, `audio_chart.jpg`, codec/LUFS/peak/motion metrics). `publish` uploads `final.mp4`, `preview.mp4`, and `thumbnail.jpg` to R2 with signed HTTPS Range URLs.",
    annotations: { readOnlyHint: true, idempotentHint: false, destructiveHint: false, openWorldHint: true },
    inputSchema: z.object({
      project_id: z.string().describe("Target project ID."),
      action: z.enum(["audit", "publish"]).describe("'audit' or 'publish'."),
      waive_audit_reason: z.string().optional().describe("Optional note."),
      creative_dna: z.record(z.string(), z.unknown()).optional().describe("Optional factual tags saved on publish."),
      thumbnail_time_s: z.number().min(0).optional().describe("Timestamp (s) in final.mp4 for thumbnail.jpg."),
      thumbnail_path: z.string().optional().describe("Project-relative custom cover image path."),
    }),
  },
  {
    name: "job_status",
    title: "Job Status",
    description: "Long-poll an async GitHub Actions `job_id` (up to 55s, default 25s) until completion.",
    annotations: { readOnlyHint: true, idempotentHint: true, destructiveHint: false, openWorldHint: false },
    inputSchema: z.object({
      job_id: z.string().describe("Async job ID."),
      wait_seconds: z.number().min(0).max(55).default(25).describe("Long-poll wait (0..55s)."),
    }),
  },
];
