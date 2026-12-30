export const STUDIO_CHARTER = `OneAll Cloud Video Workstation (v19.0 · $0 Cloudflare R2 + GitHub Actions 18-way Matrix CPU)
Neutral cloud filmmaking & rendering workstation exposing full native developer libraries:
- Visual & Render: Remotion v4, React 18, Tailwind 4, 14 cached Vietnamese/editorial fonts (Be Vietnam Pro, Playfair Display, Instrument Serif, Space Grotesk, JetBrains Mono...), Three.js/R3F/Drei (Callout3D, GLBModel3D, StudioLighting3D, FilmFinish, PostFX3D), 1-pass Globe3DStage, MapLibre GL v6, lucide-react, D3, ECharts, Matter.js, Rough.js, Flubber, GSAP, Shiki, FFmpeg, Playwright, D2, Python Sandbox.
- Audio, Vision & Media: VieNeu-TTS (seg_cache), Kokoro-ONNX, faster-whisper (atWordInSeg), aubio, DeepFilterNet, Rhubarb, BiRefNet, Depth-Anything-V2, web/news/press extraction, Stock/CC0 media, focus_uv/mapUvToRect, providers.json, 7-day signed outputs.

Before producing a video, read the production mandate:
  studio_knowledge(action="read", scope="skills", path="oneall-studio/SKILL.md")
(or MCP resource \`studio://skill\`; equipment ref: \`oneall-studio/references/workstation_tools.md\`). Poll async jobs via \`job_status(job_id=..., wait_seconds=55)\`.`;

export const STUDIO_CAPABILITIES = `# OneAll Cloud Video Workstation — Native Stack (v19.0)

## Storage & Instant Operations ($0 Cloudflare Worker + R2, < 200ms)
- \`project_workspace\`: create/open/status (Live Dashboard + server_date_utc), list_projects, list_files, read_file (line pagination), write_file, batch_write (<= 30 files), patch_file, patch_text, inspect_image_grid (assets board, storyboard board, or 0..1 UV ruler), relay_handoff, trace_report, delete.
- \`studio_knowledge\`: read/write/append/list across \`skills\` (\`oneall-studio/SKILL.md\`, \`oneall-studio/references/workstation_tools.md\`), \`library\` (LUTs, SFX, NASA Earth textures, @primitives), and \`providers\` (\`providers.json\`).
- \`timeline_otio\`: \`storyboard_board\` ($0 sequential visual wall from storyboard.md), \`lint_script\` ($0 spoken_readthrough mirror), \`overview\` (4-track timeline_map.jpg), \`build\`, \`validate\`, \`apply_jl_cut\`, \`compile_score\`, and \`preflight\` (tsc + staticFile + scoped cue & captions check).
- \`audio_and_timing(list_voices)\`: $0 voice preset catalog.

## Research, Media & Vision (GitHub Actions $0)
- \`research_and_trends\`: \`web_research\` (news/web/trends), \`find_real_media\` (article text + HD press images + candidates_grid.jpg), \`capture_webpage\` (Playwright 2x PNG + focus_bbox/focus_uv), \`inspect_video\` (MM:SS strip), \`sea_route\` (GeoJSON maritime path), \`yt_transcript\`, \`yt_metadata\`, \`deconstruct_video\`.
- \`fetch_or_call_media\`: Full-HD \`stock_video\`, \`stock_image\`, \`model_3d\` (Smithsonian/NASA/Poly Haven), \`vector_svg\`, \`music\`, \`sfx\` (Freesound/Openverse/Wikimedia), and \`provider_api\` (\`providers.json\`).
- \`ingest_asset\`: single or parallel batch (<= 8 items) with optional \`note\` & preprocessing (\`remove_bg_birefnet\`, \`depth_map_3d\`, \`vectorize_svg\`, \`auto_reframe_9x16\`, \`denoise_deepfilternet\`) -> auto-generates \`assets/manifest.json\` & \`scenes_src/_assets.ts\` (with \`focus_uv\`/\`subject_uv\` + \`mapUvToRect\`).

## Audio, Timing & Mastering (GitHub Actions $0 · 0% Torch)
- \`audio_and_timing\`: \`full_audio_pipeline\`, \`tts\` (VieNeu-TTS / Kokoro-ONNX / voice cloning + SHA-256 per-segment \`seg_cache\`), \`align_whisper\` (monotonic 0-overlap + punctuation merge + \`timing_warnings\`), \`detect_beats_and_drops\`, \`denoise_and_enhance\`, \`cut_silences\`, \`lip_sync_visemes\`, \`synth_sfx\`, \`mix_master_audio\` (dialogue + music sidechain + silence_windows + SFX -> \`audio/master_mix.wav\` + \`audio_chart.jpg\`).
- Auto-outputs on speech/beat lock: \`timeline_master.md\` + \`scenes_src/_cues.ts\` (\`atWordInSeg\`, \`atWordInRange\`, \`segmentRange\`, \`nearestBeat\`).

## Visual Engine, Preview, Sandbox & 18-Way Matrix Render (GitHub Actions $0)
- Installed Node stack (\`remotion_base\`): \`remotion@4.0.550\` + all \`@remotion/*\`, \`react@18.3\`, \`tailwindcss@4.3\`, \`three@0.170\` + \`@react-three/fiber\` + \`@react-three/drei\` + \`@react-three/postprocessing\`, \`maplibre-gl@6.23\`, \`world-atlas\`, \`topojson-client\`, \`d3@7.9\`, \`echarts@6.1\`, \`matter-js\`, \`roughjs\`, \`flubber\`, \`gsap\`, \`katex\`, \`shiki\`, \`codehike\`, \`lucide-react\`, \`lottie-web\`, \`@rive-app/canvas\`, \`playwright-core\`.
- Cached offline Vietnamese/editorial Google Fonts (\`oneall-visual-v3\`): \`Be Vietnam Pro\`, \`Playfair Display\`, \`Instrument Serif\`, \`Space Grotesk\`, \`Plus Jakarta Sans\`, \`JetBrains Mono\`, \`Oswald\`, \`Inter\`.
- Optional headless plumbing in \`@primitives\`: \`ContinuityTrack\`, \`Transitions\`, \`DeterministicMap\`, \`GeoUtils\`, \`Globe3DStage\`, \`Cinema3D\` (\`CameraRig3D\`, \`Callout3D\`, \`GLBModel3D\`, \`StudioLighting3D\`, \`FilmFinish\`, \`PostFX3D\`, \`GroundStage3D\`), \`SyncedCaptions\`, \`WhisperSync\`, \`SafeZone\`, \`ParallaxPhoto25D\`, \`BeatSync\`.
- \`preview_frames\`: 3 focused modes — \`lookdev\` (720p full-range single component/scene), \`av_review\` (full timeline or \`start_s\`/\`duration_s\`/\`sample_fps\` zoom with waveform/dB + optional MP3), \`motion_burst\` (consecutive frames at any timestamp).
- \`exec_compute\`: open shell/Python/FFmpeg/Sandbox escape hatch (\`install_packages\` supported for Manim, Matplotlib, etc.).
- \`render_scenes\`: 18-way parallel GitHub Actions Matrix CPU (72 vCPU, \`$0\`; \`remotion\`, \`ffmpeg\`, \`playwright\`, \`d2_svg\`, \`sandbox\`) + \`auto_assemble=true\`.
- \`assemble_and_master\`: muxes \`audio/master_mix.wav\` with lossless \`-c:v copy\` fast-path (native R2 multipart upload >80 MB) -> \`final.mp4\`, \`preview.mp4\`, \`thumbnail_clean.jpg\`.
- \`qc_and_publish\`: \`audit\` (\`contact_sheet.jpg\` + \`audio_chart.jpg\` + physical checks) -> \`publish\` (7-day signed R2 HTTPS Range 206 URLs).`;

export const STUDIO_PROMPTS: Record<
  string,
  {
    description: string;
    arguments: Array<{ name: string; description: string; required?: boolean }>;
    template: (args: Record<string, string | undefined>) => string;
  }
> = {
  "make-video": {
    description: "Produce a professional video in any genre using OneAll Cloud Video Workstation v19.",
    arguments: [
      { name: "topic", description: "Topic, brief, or creative goal for the video", required: true },
      { name: "aspect", description: "Optional aspect ratio (16:9, 9:16, 1:1, 4:5, 21:9)", required: false },
      { name: "duration_s", description: "Optional target duration in seconds (omit for natural meaning-driven runtime)", required: false },
    ],
    template: (args) =>
      `Produce a professional video for: "${args.topic ?? ""}"` +
      `${args.aspect ? ` (aspect: ${args.aspect})` : ""}` +
      `${args.duration_s ? ` (target duration: ~${args.duration_s}s)` : ""}.\n` +
      `First read \`studio_knowledge(action="read", scope="skills", path="oneall-studio/SKILL.md")\`, research fresh verified facts & real media deeply first, then use all native workstation tools freely to craft a cohesive, cinema-grade video.`,
  },
};
