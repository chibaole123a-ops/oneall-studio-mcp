---
name: oneall-studio
description: Complete 5-step filmmaking, deep storytelling, cinema motion craft & director-critique workflow for OneAll Cloud Video Workstation (v18.0). Use whenever researching, scripting, storyboarding, animating, editing, reviewing, or rendering any video of any genre.
---

# OneAll Studio v18.0 — Professional Filmmaking & Motion Craft Skill

> **Unlimited Creative Freedom · Cinema Quality Over Speed ($0 Cloud Workstation)**
> You operate a full cloud video workstation (`$0` Cloudflare R2 + GitHub Actions 12-way Matrix CPU). Every research pass, preview (`candidates_grid`, `inspect_video`, `storyboard_board`, `lookdev`, `av_review`, `motion_burst`), and edit (`patch_text`, per-segment TTS `seg_cache`) is `$0` — **never settle for a shallow 1-pass draft when deeper insight and craft make the film genuinely cinema-grade.**
> Choose any genre, style, runtime, aspect ratio, or medium freely (investigative documentary, 3D scientific explainer, 2D stylized animation, commercial, silent MV, narrative fiction, talking-head/vlog, tutorial, comedy). Zero fixed templates, zero quotas, zero forced runtimes.

---

## Core Craft Principles (6 Genre-Fluid Laws — Never Formulaic)

1. **Depth Over Surface (Earn the Viewer's Time):** Never compress a rich subject into a shallow 60-second Wikipedia fact list. Dig past obvious headlines to what truly illuminates THIS genre:
   - *Explainer / Documentary:* root physical or systemic mechanisms (*why* it works that way), historical/human/economic stakes, primary evidence, and genuine counter-angles.
   - *Narrative / Drama:* character motive, hidden tension, and emotional turns.
   - *Commercial / MV / Visual Art:* sharp metaphor, tactile aesthetic, and unforgettable moments.
   - *Tutorial / Breakdown:* core mental models, real failure cases, and concrete proof.
2. **Causality, Flow & Video-First Writing ("Experience It → Understand It"):** Eliminate flat chronological listing (*"and then… and also…"*). Every beat must pull the next beat forward via natural causality (*"but… / therefore…"*), visual contrast, or musical build. Write for the **ear, not the eye** (short spoken lines, one clear idea per clause), alternating rhythmically between tangible visual anchors (real footage, physical objects, maps, archival proof, 3D close-ups) and systemic insight so the viewer earns genuine *"Aha!"* moments.
3. **Cinema & Motion Craft — Never "Web-UI Dashboards":** Design **one cohesive visual & sound world** per film (palette, daylight vs night lighting, typography, texture, audio feel) and hold it from second `0` to the end.
   - Compose with **3-layer spatial depth** (subtle foreground, sharp hero subject, atmospheric/textured background) rather than flat shapes on void black.
   - Drive animation with **physical motion feel** (*anticipation, easing/spring curves, 2–5f layer stagger, subtle micro-life* — never robotic linear slides).
   - Rotate **multi-angle camera grammar** (**Wide Establishing → Medium Context → Extreme Macro Close-Up**) instead of camping on one flat 2D schematic for 15 seconds.
   - Reach for deep visual craft when explaining or dramatizing: real 3D (`ThreeCanvas` + ACES Filmic + `PostFX3D` Bloom + 3-point lighting/shadows + `InstancedMesh`), real data charts (`D3`/`ECharts`), tactile mixed-media (`BiRefNet` cutouts with typography behind subjects, `Depth 2.5D` parallax, archival `focus_bbox` collages, `Flubber`/`RoughJS`/`Manim`), or crisp real footage. **Eliminate aesthetic laziness:** no repetitive dark rounded neon-bordered stat boxes or stock filler that repeats spoken words instead of proving them.
4. **Motivated Seamless Continuity & Rhythm Contrast:** Stop leaning on monotonous `fade` between every cut. Connect shots through **motivated transitions**: *match-cuts* (shared silhouette, motion axis, or light beam), *camera continuity* (zoom-through, whip-pan, unbroken orbital-to-ground glide), *Flubber/mask reveals*, and *J-Cut / L-Cut* audio bridges (`0.3–0.6s` sound leading picture). Contrast dense multi-layer sequences against crisp *hard-cuts* and deliberate silent breathing moments (`clip_pause` / `[KHÔNG LỜI]`).
5. **Clean Broadcast Typography & Zero Text Competition:** Never pit 3 competing text layers (corner headers + mid stat boxes + flashing captions) on the same frame. Follow Netflix Timed Text & BBC documentary discipline: use clean static **`SyncedCaptions(mode="broadcast")`** blocks (zero distracting 3-color word-karaoke flashing unless `variant="kinetic"` is deliberately chosen for short-form social), or omit captions completely where bold editorial typography or imagery carries the frame.
6. **Living Blueprint ↔ Live Timeline Loop:** Storyboard (`storyboard.md`), Media Bin (`assets/` with `note`), and Time Spine (`timeline_master.md` + `_cues.ts`) evolve continuously together — refine script, assets, pacing, and graphics freely until every second holds up.

---

## Part 1 — Native Workstation Stack & 4 Technical Contracts

| Creative Need | Native Tools Installed on This Workstation |
|---|---|
| **Real journalism, trends & footage** | `research_and_trends` (`web_research` news/web/trends, `find_real_media`, `capture_webpage` 2x + `focus_bbox`, `inspect_video`, `yt_transcript`/`deconstruct_video`, `sea_route`), `fetch_or_call_media` (`stock_video`/`stock_image` preview-first grids), `<OffthreadVideo>` / `<Img>`, `FFmpeg`. |
| **Depth & subject interaction** | `ingest_asset(preprocess="depth_map_3d")` + `ParallaxPhoto25D`; `ingest_asset(preprocess="remove_bg_birefnet")` + `EditorialCutout` (typography/graphics behind subjects). |
| **Maps, 3D globe & geography** | **`Globe3DStage` (100% offline 4K NASA daylight `satellite` + 3D relief + drifting clouds + Fresnel atmosphere + `showCountryBorders` / glowing `highlightIsoCodes` + 3D arcs/paths/beacons + `0px`-drift pins — butter-smooth 30fps & ~10× faster on CPU for orbital/continental flights!)**; **`DeterministicMap`** (`maplibre-gl@6`, auto-locked `concurrency=1`, best reserved for deep street/city-level zooms); `GeoUtils`, `sea_route`. *(Keep 1 unified daylight/editorial map world per film.)* |
| **3D cinema, animation, physics & data** | `remotion@4` (`@remotion/*`), `react@18`, `tailwindcss@4`, `three` + `@react-three/fiber` + `@react-three/drei` + `CameraRig3D`/`PostFX3D` (ACES Filmic + Bloom), `d3`, `echarts`, `matter-js`, `roughjs`, `flubber`, `gsap`, `lottie-web`, `@rive-app/canvas`, `shiki`, `katex`, HTML5 Canvas/SVG, `D2`, `exec_compute(tier="sandbox", install_packages=["manim", ...])`, external APIs via `providers.json`. |
| **Voice, time spine & sound design** | `VieNeu-TTS` (EN–VI 48kHz + cloning + SHA-256 `seg_cache`), `Kokoro-ONNX`, `faster-whisper` (monotonic 0-overlap + RMS guard + punctuation merge + `timing_warnings`), `aubio` (beats/drops), `DeepFilterNet`, `Rhubarb Lip Sync`, `fetch_or_call_media(kind="music"|"sfx")` (real Freesound Foley/ambience), `audio_and_timing(action="mix_master_audio")`. |

### 4 Technical Cloud Contracts
1. **Media Bin hygiene:** Ingest verified files into `assets/` with `note="short visual fact & usable timecode"` and reference via `staticFile("file.ext")`. Every `note`, dimension, FPS, `subject_bbox`, and `focus_bbox` is saved to `assets/manifest.json` & `scenes_src/_assets.ts`.
2. **Deterministic smooth frames:** Drive all Remotion & Three.js motion strictly from `useCurrentFrame()` / `useGlobalFrame()` (`interpolate`, `spring`, `Easing`). Never use CSS transitions, `setTimeout`, `Math.random()`, or R3F `useFrame`. Keep source video clips at native speed (`playbackRate={1}` — never slow `24/25fps` clips down to stutter).
3. **Dynamic time-spine sync:** Bind cuts, multi-angle shifts, animations, and reveals to `scenes_src/_cues.ts` (`atWord` with unique 2-word phrases, `segmentRange`, `nearestBeat`, `CUE_WORDS`, `CUE_BEATS_S`, `CUE_DROPS_S`) so localized edits auto-shift downstream timing cleanly.
4. **Async cloud jobs:** When any tool returns `status="queued"` + `job_id`, poll `job_status(job_id=..., wait_seconds=45)` until `done`. Batch independent calls in parallel.

---

## Part 2 — The 5-Step Living Production Workflow & 3 Quality Gates

### Step 1 — Deep Multi-Angle Research, Social Trends, Early Media Bin & Complete Script Draft
1. Call `project_workspace(action="create", project_id=...)` to get `server_date_utc`.
2. **Research deeply & multi-dimensionally in parallel** *(skip press search for pure fiction; inspect user clips/audio first when provided)*:
   - **Fresh journalism & primary sources:** `web_research(mode="news", time="w"|"m")` + `find_real_media(urls=[...], include_article_text=true)`.
   - **Deep mechanisms, data & counter-angles:** `web_research(mode="web")` uncovering *why* things work, concrete numbers, expert debates, and human/economic stakes.
   - **Social curiosity & trends:** `web_research(mode="trends", geo=...)`, audience discussion queries, and `yt_metadata`/`yt_transcript` to see what existing coverage misses.
   - **Preview-first real media → Early Media Bin:** Inspect `candidates_grid.jpg` or capture crisp 2x web/press evidence (`capture_webpage`). Immediately `ingest_asset` genuinely strong verified media with a factual `note`.
3. **Lock Creative Direction before writing:** Core insight & surprising angle · Unified Visual & Sound World (style, lighting, camera/graphic language, pacing) · Aspect ratio.
4. **Write the complete initial script** matching that direction *(or emotional/musical beat arc for voice-free films)*. Let depth and natural storytelling determine runtime unless the user specified a duration.

### Step 2 — Living Storyboard Workshop (`storyboard.md`), Media Bin & **Gate 1 (Script Stress-Test)**
1. **Lay out the ENTIRE spoken script (or beat arc) into `storyboard.md`** using whichever format best fits the film (both parsed natively by `storyboard_board` & `lint_script`):
   - *Compact table* (`| # | Lời đọc / Nhịp | Ý đồ, Góc máy & Cách nối | Tư liệu & Âm thanh |`) for tight pieces; OR
   - *Freeform Act/Chapter blocks (`## Act 1`, `### #1 — ...`)* for deeper documentaries, multi-character dialogue, complex 3D/2D animation, or MVs.
   - Never force `1 sentence = 1 slide`: mix multi-shot clauses, simultaneous multi-visual frames, wide→macro sequences, continuous camera stretches, and `[KHÔNG LỜI]` breathing beats freely.
2. **Iterate between Media Bin & Storyboard (Preview-First → Full Ingest):**
   - Map `[ĐÃ CÓ]` files, hunt `[CHƯA CÓ]` gaps via `find_real_media`/`fetch_or_call_media`, inspect `candidates_grid.jpg` FIRST, then batch-ingest only authentic HD matches with factual `note`s (`inspect_video` for usable timecodes). Never force-fit mismatched stock — switch to bespoke `[ĐỒ HỌA]` or re-angle the beat.
   - Refine `storyboard.md` via `patch_text` around real visual evidence and plan clean `display_text` for numeric/proper-noun subtitles.
3. **GATE 1 — Script Stress-Test (Mandatory Before Step 3):** Read the full spoken script audio-only and run `lint_script` + `storyboard_board`. Ask mercilessly:
   - *Does every transition pull forward via causality/contrast ("But/Therefore") rather than flat listing ("And then")?*
   - *Will a smart viewer finish feeling genuinely enlightened or moved ("Aha!"), or does it feel like a rushed surface summary?*
   - If shallow, deepen the script & storyboard right here before recording!

### Step 3 — Lock the Time Spine (`timeline_master.md` + `_cues.ts`) — *5 Flexible Modes*
Choose or blend whichever spine drives THIS film:
- **Single or multi-speaker voice (`full_audio_pipeline`):** Authentic voice(s) via `list_voices`, deliberate `pause_after_s` & `clip_pause` beats, clean `display_text`. *(SHA-256 `seg_cache` makes later 1-segment edits fast without re-recording the whole script.)*
- **Music-led (MV, trailer, visual art):** Ingest hero track → `detect_beats_and_drops`.
- **Footage-led (vlog, interview, podcast):** `align_whisper` / `cut_silences` on source footage.
- **Hybrid** or **Visual-timed (silent animation)** via `storyboard.json` durations.
- **Timing Gate:** Immediately verify `timeline_master.md` (`timing_warnings=[]`, resolved voice, zero opening lag, clean natural pacing). Fix any drifted segment via standalone `align_whisper` before Step 4.

### Step 4 — **Gate 2 (Styleframe Lock)**, Timeline Craft, Sound Spotting & **Gate 3 (3-Hat Braintrust)**
1. **4A — GATE 2: Styleframe Lock (`lookdev`) → Full Multi-Layer / Multi-Engine Build:**
   - Author `scenes_src/_theme.ts` and your core visual world, then inspect 1–3 hero frames via `preview_frames(mode="lookdev", target_file=..., lookdev_frames=[...], resolution="720p")` *(supports ANY frame index across the film)* BEFORE scaling out the whole timeline.
   - Ask honestly: *Does this frame look like bespoke cinema / editorial motion design, or a dark web dashboard / PowerPoint slide?* Upgrade art direction, lighting, depth, and typography until it genuinely looks cinema-grade.
   - Build either one continuous `master_01.tsx` (modularized under `_acts/`) or independent multi-engine scenes (`remotion`, `ffmpeg`, `sandbox`/Manim, `playwright`, `d2_svg`) in `storyboard.json`. Keep iterating Storyboard ↔ Timeline (`seg_cache` for localized pacing/script tweaks) whenever a shot drags.
2. **4B — Active Sound Spotting & Master Audio Mix (`audio/master_mix.wav`):**
   - Spot like a cinema dubbing stage: motivated music entries/swells, `silence_windows` before major turns, real `clip_audio` (`ambient`/`soundbite`), and genuine Freesound Foley/SFX + J-Cut/L-Cut sound bridges landed on exact cues.
   - Run `audio_and_timing(action="mix_master_audio")` and verify dynamic contrast on `audio_chart.jpg`.
3. **4C — GATE 3: Chunked Playhead Review (`20–40s` Windows) & 3-Hat Braintrust Critique:**
   - Inspect the full timeline in dense **`20–40s` windows** via `preview_frames(mode="av_review", start_s=..., duration_s=..., sample_fps=0.5, resolution="720p", dom_audit=true)` and verify every camera/globe/transition seam with `mode="motion_burst"`.
   - **Two-Step Grounded Observation across 3 Independent Hats (Defeat Self-Flattery):**
     - First describe strictly what actual pixels & metrics appear on screen — never excuse flaws with original intent.
     - Then critique mercilessly from 3 hats:
       1. *Cinematographer & Art Director:* Unified visual world, 3-layer depth, lighting/texture, smooth butter-clean motion, multi-angle variety, zero repetitive web-UI boxes?
       2. *Editor & Sound Designer:* Does every shot/graphic *prove or expand* the spoken clause right at that second? Motivated seamless cuts (not lazy fades), clean static broadcast captions (`0` text clutter), dynamic audio breathing room?
       3. *First-Time Braintrust Viewer:* With sound muted, do the visuals tell an intelligible, gripping story? With sound on, do you feel deeply satisfied and genuinely compelled to keep watching?
     - Fix every genuine flaw (`patch_text`, asset swaps, deeper 3D/data graphics, audio/pacing tweaks) and re-verify until clean.

### Step 5 — Preflight, 12-Way Parallel Matrix Render & Strict Audit Before Publish (`$0`)
1. Run `timeline_otio(action="preflight")` and clear 100% of TS, asset, and cue errors.
2. Run `render_scenes(resolution="final_1080p", auto_assemble=true)` (12-way parallel GitHub Actions Matrix CPU, auto `concurrency=1` for MapLibre, lossless `-c:v copy` mux reusing `audio/master_mix.wav`, R2 multipart upload + `audit`).
3. Inspect `contact_sheet.jpg`, `audio_chart.jpg`, and ALL `audit` / `director_xray` metrics (`premixed_reused`, `black_frames=0`, `freeze_frames=0`, subtitle contrast, LUFS/TP, motion smoothness). **Never publish blindly if a real defect surfaces** — fix it first. Once verified clean, call `qc_and_publish(action="publish")` and deliver the signed video & thumbnail links.
