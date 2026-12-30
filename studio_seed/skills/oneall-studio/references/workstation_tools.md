# OneAll Studio v19.0 — Neutral Workstation Equipment & Technical Contracts

> Pure neutral equipment sheet for the `$0` OneAll Cloud Video Workstation. Use any combination of tools that best serves your creative direction.

## 1. Installed Production Stack

| Domain | Available Native Tools & Libraries |
|---|---|
| **Research & Real Evidence** | `research_and_trends` (`web_research`, `find_real_media`, `capture_webpage` 2x + `focus_bbox`, `inspect_video`, `yt_metadata`/`yt_transcript`/`deconstruct_video`, `sea_route`), `fetch_or_call_media` (`stock_video`/`stock_image` preview grids), `<OffthreadVideo>` / `<Img>`, `FFmpeg`. |
| **Depth, Cutouts & Optical Finish** | `ingest_asset(preprocess="depth_map_3d")` + `ParallaxPhoto25D`; `ingest_asset(preprocess="remove_bg_birefnet")` + `EditorialCutout`; `FilmFinish` (opt-in global film grain, vignette, color grade/tint); 3 `.cube` LUTs (`warm_film_kodak`, `cinematic_teal_orange`, `clean_editorial_contrast`) in `studio_seed/library/luts/`. |
| **Cached Editorial & Broadcast Fonts** | Pre-installed offline with full Vietnamese diacritics: **`Be Vietnam Pro`**, **`Playfair Display`**, **`Instrument Serif`**, **`Space Grotesk`**, **`Plus Jakarta Sans`**, **`JetBrains Mono`**, **`Oswald`**, **`Inter`**, **`Noto Sans`**, **`Liberation Sans`**. |
| **2D Motion, Vectors, Data & Shaders** | `remotion@4` (`@remotion/*`), `react@18`, `tailwindcss@4`, `lucide-react`, `d3`, `echarts`, `matter-js`, `roughjs`, `flubber`, `gsap`, `lottie-web`, `@rive-app/canvas`, `shiki`, `katex`, HTML5 Canvas/SVG, `D2`, `playwright`, `exec_compute(tier="sandbox", install_packages=["manim", ...])`, external APIs via `providers.json`. |
| **3D Cinema & Precision Anchors** | `three` + `@react-three/fiber` + `@react-three/drei` + `CameraRig3D` / `resolveCameraFrame` + **`Callout3D`** (`0.0px`-drift 3D→2D projected labels) + **`GLBModel3D`** (`.glb/.gltf` loader) + **`StudioLighting3D`** (offline procedural HDRI reflections) + `PostFX3D` (ACES Filmic + Bloom) + `GroundStage3D`. |
| **Maps & 3D Globe** | **`Globe3DStage`** (100% offline NASA Earth + Natural Earth 50m `showCountryBorders` / `highlightIsoCodes` + single-pass Fresnel atmosphere + auto safe-margin pin culling + 3D arcs/paths/beacons); **`DeterministicMap`** (`maplibre-gl@6`, auto `concurrency=1`); `GeoUtils` (`validateSeaRoute`, `latLonToVec3`), `sea_route`. |
| **Voice, Time Spine & Sound** | `VieNeu-TTS` (48kHz EN–VI + cloning + SHA-256 `seg_cache`), `Kokoro-ONNX`, `faster-whisper` (monotonic 0-overlap + punctuation merge + `timing_warnings`), `aubio` (beats/drops), `DeepFilterNet`, `Rhubarb Lip Sync`, `fetch_or_call_media(kind="music"|"sfx")`, `audio_and_timing(action="mix_master_audio")`. |
| **Inspection, Matrix Render & Delivery** | `timeline_otio` (`lint_script`, `storyboard_board`, `preflight`), `preview_frames` (`lookdev` full-range, `av_review` with `dom_audit`, `motion_burst`), `render_scenes` (18-way parallel CPU Matrix, `auto_assemble=true` lossless `-c:v copy` mux + `audit`), `qc_and_publish(action="publish")` (7-day signed HTTPS Range URLs). |

---

## 2. Five Technical Contracts (Correct-by-Construction)

1. **Media Bin & Pixel-Exact Overlays:** Ingest verified files into `assets/` with a factual `note` and reference via `staticFile("file.ext")`. Use `ASSETS[key].focus_uv` / `subject_uv` + `mapUvToRect()` from `scenes_src/_assets.ts` for exact press highlights and image framing without pixel guessing.
2. **Deterministic Frame Motion:** Drive all Remotion and Three.js motion strictly from `useCurrentFrame()` / `useGlobalFrame()` (`interpolate`, `spring`, `Easing`). Never use CSS transitions, `setTimeout`, `Math.random()`, or R3F `useFrame`. Keep source video clips at `playbackRate={1}`.
3. **Scoped Time-Spine Cues:** Use `atWordInSeg(segIdx, phrase)` or `atWordInRange(phrase, minSec, maxSec)` from `scenes_src/_cues.ts` (alongside `segmentRange`, `nearestBeat`, `CUE_WORDS`, `CUE_BEATS_S`, `CUE_DROPS_S`) so repeated words never collide across sections.
4. **Exact 3D Projection & Maritime Routes:** Annotate moving 3D meshes with `Callout3D` / `project3DToScreen()` rather than hardcoded 2D coordinates; generate real ocean paths with `sea_route` (or check `validateSeaRoute`) so routes never cut across land.
5. **Async Cloud Jobs:** Whenever a tool returns `status="queued"` + `job_id`, poll `job_status(job_id=..., wait_seconds=55)` until `done`. Batch independent calls in parallel.
