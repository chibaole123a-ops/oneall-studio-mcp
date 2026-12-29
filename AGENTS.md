# OneAll Cloud Video Workstation MCP — Workspace Rules (`AGENTS.md`)

> Architecture: **v18.0** — Two-Layer Clean Separation:
> 1. **Layer 1 (MCP Server = Neutral Cloud Video Workstation, `$0`):** Cloudflare Worker + R2 (`<200ms` file/board/stream + native R2 Multipart Upload `>80 MB`) + GitHub Actions 12-way Matrix CPU (`$0`, warm versioned caches via 5-day cron, smart per-tool R2 `skip_prefixes`, Webpack 5 filesystem cache). Exposes 100% native developer libraries (`remotion@4`, `three`/`R3F`/`PostFX3D`, offline 4K NASA `Globe3DStage` + Natural Earth border/country highlights, `maplibre-gl@6` auto `concurrency=1` + `2×RAF` commit, `d3`, `echarts`, `matter-js`, `roughjs`, `flubber`, `shiki`, `ffmpeg`, `playwright`, `d2`, `python sandbox`, `VieNeu-TTS` + `seg_cache`, `Kokoro-ONNX`, `faster-whisper` + RMS guard + standalone punctuation merge, `aubio`, `DeepFilterNet`, `BiRefNet`, `Depth-Anything-V2`, media search, `providers.json`), Netflix/BBC `broadcast` `SyncedCaptions`, Media Bin `note` + multi-format Storyboard parser, 11 minimal `@primitives` plumbing modules, and 3 focused preview modes (`lookdev` full-range, `av_review`, `motion_burst`). Zero Modal / GPU remnants.
> 2. **Layer 2 (Single Skill = `studio_seed/skills/oneall-studio/SKILL.md`):** Unified 5-step living production workflow, 6 genre-fluid cinema/storytelling craft principles (Depth Over Surface, Causality & Experience→Understand Flow, Cinema & Motion Craft over Web-UI, Motivated Seamless Continuity, Broadcast Typography & Zero Text Competition, Living Blueprint↔Timeline), and 3 anti-self-flattery gates (Script Stress-Test, Styleframe `lookdev`, 3-Hat Braintrust Critique).

## 1. Local Machine & Isolation Discipline
- Keep all code, dev tooling, tests, and config strictly inside `g:\oneall`.
- **DO NOT** install global npm packages (`npm install -g` forbidden) or heavy local media/AI binaries (Docker, FFmpeg, Chromium, Remotion, ONNX, PyTorch).
- Cloudflare CLI runs from `gateway/node_modules` via `npm exec --prefix gateway -- cf ...` (never install `wrangler` or create `wrangler.toml`/`wrangler.jsonc`).
- Python dev env lives in `g:\oneall\.venv` (lightweight only: `pydantic`, `pytest`, `ruff`).
- Always run `powershell -ExecutionPolicy Bypass -File scripts/check.ps1` (`$0`) before any deploy or push.

## 2. Cloud Resources (Isolated — Never Touch Unrelated Resources)
- **Cloudflare (Isolated Account — Secrets in Cloudflare Worker Secrets only):**
  - Worker: `oneall-studio-mcp`
  - KV: `oneall-oauth-kv` (`OAUTH_KV`), `oneall-studio-kv` (`STUDIO_KV`)
  - R2: `oneall-studio-media` (`MEDIA_BUCKET`; 7d `uploads/`, 14d `outputs/`)
- **GitHub Actions (`chibaole123a-ops/oneall-studio-mcp`, public compute repo, `contents: read` least-privilege, secrets strictly in GitHub Encrypted Secrets):**
  - Workflows: `.github/workflows/studio-job.yml`, `studio-render-matrix.yml`, `keep-cache-warm.yml`

## 3. Cloudflare Workers & Security Rules (`gateway/`)
- Free Tier (10ms CPU / 128 MB RAM): Web Crypto SHA-256 + `timingSafeEqual`; enforce `base64 <= 2.5 MiB` on `ingest_asset` (`PUT /upload/:token` <= 100 MB); stream `MEDIA_BUCKET.get()` with HTTP `Range` (`206`). Never destructure `ctx`.
- Auth: static `STUDIO_BEARER_TOKEN` check on `/mcp` before `OAuthProvider` (OAuth 2.1 + PKCE + CIMD with `global_fetch_strictly_public`).
- Never commit secrets or tokens to source control.

## 4. Python Compute & Visual Engine Rules (`modal_studio/`)
- 100% Torch-Free Python 3.12 media stack; `VieNeu-TTS` never falls back to comedy presets (`"Adam bựa"`); Whisper compilation enforces monotonic 0-overlap timestamps and writes both `scenes_src/_cues.ts` and `timeline_master.md`.
- Shared `net_safety.py` enforces public HTTP(S) SSRF checks + 250 MiB download cap; `exec_compute` runs with `build_sanitized_exec_env()`.
- `assemble_and_master` defaults `anti_banding_grain=False` so clean CRF-18 renders use lossless `-c:v copy` fast-path with R2 `mtime` preservation (`premixed_reused=true`).
- MCP responses remain compact valid JSON (`2400`/`6000`/`8000` chars) with images returned in 3 formats (`ImageContent <= 500 KB` + signed R2 HTTPS URL + JSON).
