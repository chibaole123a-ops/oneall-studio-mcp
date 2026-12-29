export const STUDIO_CHARTER = `OneAll Cloud Video Workstation (v17.0 · $0 Cloudflare R2 + GitHub Actions Matrix CPU)
Neutral cloud filmmaking & rendering workstation exposing full native developer libraries:
- Visual & Render: Remotion v4 (@remotion/*), React 18, Tailwind 4, Three.js / R3F / Drei, MapLibre GL v6 (terrain3D), D3, ECharts, Matter.js, Rough.js, Flubber, GSAP, KaTeX, Shiki, Lottie/Rive, HTML5 Canvas/SVG, FFmpeg, Playwright (2x web capture), D2, and open Python/Shell Sandbox (exec_compute).
- Audio & Vision: VieNeu-TTS (EN-VI 48kHz), Kokoro-ONNX, faster-whisper (monotonic 0-overlap word timestamps -> timeline_master.md + _cues.ts), aubio beats/drops, DeepFilterNet, Rhubarb Lip Sync, Pedalboard/FFmpeg loudnorm, BiRefNet cutout, Depth-Anything-V2 2.5D, OpenCV/MediaPipe.
- Media & Extensions: Web/news/press extraction, Stock Video/Image/Music/SFX/3D CC0, and external APIs via providers.json.

Before producing a video, read the single production workflow skill:
  studio_knowledge(action="read", scope="skills", path="oneall-studio/SKILL.md")
(or read MCP resource \`studio://skill\`). Poll async jobs via \`job_status(job_id=..., wait_seconds=45)\`.`;

export const STUDIO_CAPABILITIES = `# OneAll Cloud Video Workstation — Native Stack (v17.0)

## Storage & Instant Operations ($0 Cloudflare Worker + R2, < 200ms)
- \`project_workspace\`: create/open/status (Live Dashboard + server_date_utc), list_projects, list_files, read_file (line pagination), write_file, batch_write (<= 30 files), patch_file, patch_text, inspect_image_grid (assets board, storyboard board, or 0..1 UV ruler), relay_handoff, trace_report, delete.
- \`studio_knowledge\`: read/write/append/list across \`skills\` (\`oneall-studio/SKILL.md\`), \`library\` (LUTs, SFX, 4K NASA Earth textures, 11 minimal @primitives), and \`providers\` (\`providers.json\`).
- \`timeline_otio\`: \`storyboard_board\` ($0 sequential #1..#N visual wall from storyboard.md), \`lint_script\` ($0 spoken_readthrough Radio Cut mirror), \`overview\` (4-track timeline_map.jpg), \`build\`, \`validate\`, \`apply_jl_cut\`, \`compile_score\`, and \`preflight\` (tsc + staticFile + captions check).
- \`audio_and_timing(list_voices)\`: $0 voice preset catalog.

## Research, Media & Vision (GitHub Actions $0)
- \`research_and_trends\`: \`web_research\` (news/web/trends), \`find_real_media\` (article text + HD press images + candidates_grid.jpg), \`capture_webpage\` (Playwright 2x PNG + focus_bbox/focus_bboxes), \`inspect_video\` (MM:SS strip), \`sea_route\` (GeoJSON maritime path), \`yt_transcript\`, \`yt_metadata\`, \`deconstruct_video\`.
- \`fetch_or_call_media\`: Full-HD \`stock_video\`, \`stock_image\`, \`model_3d\` (Smithsonian/NASA/Poly Haven), \`vector_svg\`, \`music\`, \`sfx\` (Freesound/Openverse/Wikimedia), and \`provider_api\` (\`providers.json\`).
- \`ingest_asset\`: single or parallel batch (<= 8 items) with optional \`note\` (Media Bin description) & preprocessing (\`remove_bg_birefnet\`, \`depth_map_3d\`, \`vectorize_svg\`, \`auto_reframe_9x16\`, \`denoise_deepfilternet\`) -> auto-generates \`assets/manifest.json\` & \`scenes_src/_assets.ts\`.

## Audio, Timing & Mastering (GitHub Actions $0 · 0% Torch)
- \`audio_and_timing\`: \`full_audio_pipeline\`, \`tts\` (VieNeu-TTS / Kokoro-ONNX / voice cloning + SHA-256 per-segment \`seg_cache\`), \`align_whisper\` (monotonic 0-overlap + RMS speech-bound guard + \`timing_warnings\`), \`detect_beats_and_drops\`, \`denoise_and_enhance\`, \`cut_silences\`, \`lip_sync_visemes\`, \`synth_sfx\`, \`mix_master_audio\` (dialogue + music sidechain + silence_windows + SFX -> \`audio/master_mix.wav\` + \`audio_chart.jpg\`).
- Auto-outputs on speech/beat lock: \`timeline_master.md\` (single chronological 00.00s->end track) + \`scenes_src/_cues.ts\`.

## Visual Engine, Preview, Sandbox & Matrix Render (GitHub Actions $0)
- Installed Node stack (\`remotion_base\`): \`remotion@4.0.550\` + all \`@remotion/*\`, \`react@18.3\`, \`tailwindcss@4.3\`, \`three@0.170\` + \`@react-three/fiber\` + \`@react-three/drei\` + \`@react-three/postprocessing\`, \`maplibre-gl@6.23\`, \`world-atlas\`, \`topojson-client\`, \`d3@7.9\`, \`echarts@6.1\`, \`matter-js\`, \`roughjs\`, \`flubber\`, \`gsap\`, \`katex\`, \`shiki\`, \`codehike\`, \`lucide-react\`, \`lottie-web\`, \`@rive-app/canvas\`, \`playwright-core\`.
- Optional headless plumbing in \`@primitives\` (11 modules): \`ContinuityTrack\`, \`Transitions\`, \`DeterministicMap\`, \`GeoUtils\`, \`Globe3DStage\`, \`Cinema3D\`, \`SyncedCaptions\`, \`WhisperSync\`, \`SafeZone\`, \`ParallaxPhoto25D\`, \`BeatSync\`.
- \`preview_frames\`: 3 focused modes — \`lookdev\` (720p single component/scene), \`av_review\` (full timeline or \`start_s\`/\`duration_s\`/\`sample_fps\` zoom with waveform/dB + optional MP3), \`motion_burst\` (consecutive frames at any timestamp).
- \`exec_compute\`: open shell/Python/FFmpeg/Sandbox escape hatch (\`install_packages\` supported for Manim, Matplotlib, etc.).
- \`render_scenes\`: 12-way parallel GitHub Actions Matrix CPU (\`remotion\`, \`ffmpeg\`, \`playwright\`, \`d2_svg\`, \`sandbox\`) + \`auto_assemble=true\`.
- \`assemble_and_master\`: muxes \`audio/master_mix.wav\` with lossless \`-c:v copy\` fast-path (and native R2 multipart upload for files >80 MB) -> \`final.mp4\`, \`preview.mp4\`, \`thumbnail_clean.jpg\`.
- \`qc_and_publish\`: \`audit\` (\`contact_sheet.jpg\` + \`audio_chart.jpg\` + physical checks) -> \`publish\` (R2 HTTPS Range 206 URLs).`;

export const STUDIO_PROMPTS: Record<
  string,
  {
    description: string;
    arguments: Array<{ name: string; description: string; required?: boolean }>;
    template: (args: Record<string, string | undefined>) => string;
  }
> = {
  "make-video": {
    description: "Produce a professional video in any genre using OneAll Cloud Video Workstation v17.",
    arguments: [
      { name: "topic", description: "Topic, brief, or creative goal for the video", required: true },
      { name: "aspect", description: "Optional aspect ratio (16:9, 9:16, 1:1, 4:5, 21:9)", required: false },
      { name: "duration_s", description: "Optional target duration in seconds (omit for natural meaning-driven runtime)", required: false },
    ],
    template: (args) =>
      `Produce a professional video for: "${args.topic ?? ""}"` +
      `${args.aspect ? ` (aspect: ${args.aspect})` : ""}` +
      `${args.duration_s ? ` (target duration: ~${args.duration_s}s)` : ""}.\n` +
      `First read \`studio_knowledge(action="read", scope="skills", path="oneall-studio/SKILL.md")\` and follow its 5-step workflow using all native workstation tools freely.`,
  },
};
