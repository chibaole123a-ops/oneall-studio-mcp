# OneAll Cloud Video Workstation MCP — Workspace Rules (`AGENTS.md`)

> Architecture: **v19.0** — Two-Layer Clean Separation:
> 1. **Layer 1 (MCP Server = Neutral Cloud Video Workstation, `$0`):** Cloudflare Worker + R2 (`<200ms` file/board/stream, **7-day** signed `outputs/*` URLs, native R2 Multipart Upload `>80 MB`, 4× transient retry) + GitHub Actions **18-way Matrix CPU (`72 vCPU`, `$0`)**, cached Vietnamese/editorial Google Fonts (`oneall-visual-v3`), smart per-tool R2 `skip_prefixes`, Webpack 5 filesystem cache, accurate Matrix wall-clock `run_trace.jsonl`. Exposes 100% native libraries (`remotion@4`, `three`/`R3F`/`drei`/`PostFX3D`/`Callout3D`/`GLBModel3D`/`StudioLighting3D`/`FilmFinish`, 1-pass `Globe3DStage` + safe-margin pins, `maplibre-gl@6` auto `concurrency=1`, `lucide-react`, `d3`, `echarts`, `matter-js`, `roughjs`, `flubber`, `shiki`, `ffmpeg`, `playwright`, `d2`, `python sandbox`, `VieNeu-TTS` + `seg_cache`, `Kokoro-ONNX`, `faster-whisper` + `atWordInSeg`/`atWordInRange`, `focus_uv`/`mapUvToRect`, `aubio`, `DeepFilterNet`, `BiRefNet`, `Depth-Anything-V2`, media search, `providers.json`). Zero Modal / GPU remnants.
> 2. **Layer 2 (Ultra-Lean Zero-Formula Skill = `studio_seed/skills/oneall-studio/SKILL.md` + Tier-3 `references/workstation_tools.md`):** Enforces deep upfront research & real-evidence accuracy first, then grants 100% creative freedom held to 4 cinema outcomes (One Cohesive World, Intentional Every Second, First-Time Mathematical Precision, Honest Audience-Eye Self-Check).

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
