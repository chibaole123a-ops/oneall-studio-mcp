"""Comprehensive unit tests for OneAll Cloud Video Workstation v17.0."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from modal_studio.config import (
    VOICE_PRESETS,
    infer_aspect_from_storyboard,
    infer_default_profile_and_safe_zone,
    resolve_tts_engine,
)
from modal_studio.engines import (
    choreography,
    mastering,
    net_safety,
    otio_builder,
    qc_gate,
    visual_utils,
    workspace,
)
from modal_studio.runner_cli import compute_matrix_chunks, execute_tool_locally

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 1. v17 Architecture Invariants (2-Layer Clean Separation, Zero Modal/GPU)
# ---------------------------------------------------------------------------


def test_v17_clean_two_layer_architecture_invariants() -> None:
    # Layer 2: Exactly 1 skill (oneall-studio/SKILL.md)
    skills_dir = REPO_ROOT / "studio_seed" / "skills"
    skill_files = sorted(p.relative_to(skills_dir).as_posix() for p in skills_dir.rglob("SKILL.md"))
    assert skill_files == ["oneall-studio/SKILL.md"]
    idx = json.loads((skills_dir / "index.json").read_text(encoding="utf-8"))
    assert idx["schema_version"] == "10.0"
    assert [s["name"] for s in idx["skills"]] == ["oneall-studio"]

    skill_text = (skills_dir / "oneall-studio" / "SKILL.md").read_text(encoding="utf-8")
    assert "Deep Research & Real Evidence First" in skill_text
    assert "Unlimited Creative Freedom" in skill_text
    assert "One Cohesive World" in skill_text
    assert "Intentional Every Second" in skill_text
    assert "lookdev" in skill_text
    assert "av_review" in skill_text
    assert "workstation_tools.md" in skill_text

    # Zero Modal / GPU legacy files
    for removed in (
        REPO_ROOT / "modal_studio" / "app.py",
        REPO_ROOT / "modal_studio" / "resources.py",
        REPO_ROOT / "modal_studio" / "workers" / "studio_sandbox.py",
        REPO_ROOT / "gateway" / "src" / "modal_client.ts",
        REPO_ROOT / "gateway" / "src" / "budget.ts",
        REPO_ROOT / "PLAN_V13.md",
        REPO_ROOT / "docs" / "archive",
    ):
        assert not removed.exists(), f"Legacy path should be removed: {removed}"

    # Minimal 11 @primitives infrastructure plumbing modules (100% native libraries kept in package.json)
    prim_dir = REPO_ROOT / "modal_studio" / "remotion_base" / "src" / "primitives"
    kept = sorted(p.name for p in prim_dir.iterdir() if p.is_file() and p.name != "index.ts")
    assert kept == [
        "BeatSync.ts",
        "Cinema3D.tsx",
        "ContinuityTrack.tsx",
        "DeterministicMap.tsx",
        "GeoUtils.ts",
        "Globe3D.tsx",
        "ParallaxPhoto25D.tsx",
        "SafeZone.tsx",
        "SyncedCaptions.tsx",
        "Transitions.tsx",
        "WhisperSync.ts",
    ]
    pkg = json.loads((REPO_ROOT / "modal_studio" / "remotion_base" / "package.json").read_text(encoding="utf-8"))
    for native_pkg in ("remotion", "three", "maplibre-gl", "d3", "echarts", "matter-js", "roughjs", "flubber", "shiki"):
        assert native_pkg in pkg["dependencies"]

    # studio_visual.py: strictly 3 preview modes (lookdev, av_review, motion_burst) and zero Modal imports
    vis_src = (REPO_ROOT / "modal_studio" / "workers" / "studio_visual.py").read_text(encoding="utf-8")
    assert "from modal_studio.resources" not in vis_src
    assert 'if mode == "lookdev":' in vis_src
    assert 'if mode == "av_review":' in vis_src
    assert 'elif mode == "motion_burst":' in vis_src
    assert 'if mode == "styleframes":' not in vis_src
    assert 'elif mode == "transition_check":' not in vis_src

    media_src = (REPO_ROOT / "modal_studio" / "workers" / "studio_media.py").read_text(encoding="utf-8")
    assert "from modal_studio.resources" not in media_src


# ---------------------------------------------------------------------------
# 2. Safe VieNeu Voice Resolution (Never Fall Back to 'Adam bựa')
# ---------------------------------------------------------------------------


class _FakeVieNeuTTS:
    def __init__(self, voices: list[str]) -> None:
        self._voices = voices

    def list_preset_voices(self) -> list[str]:
        return list(self._voices)

    def get_preset_voice(self, name: str) -> dict[str, str]:
        if name not in self._voices:
            raise KeyError(name)
        return {"id": name}


def test_resolve_vieneu_voice_never_falls_back_to_adam_bua() -> None:
    tts = _FakeVieNeuTTS(["Adam bựa", "Hải Đăng", "Trúc Ly", "Minh Đức"])

    # Unknown voice ('Binh') MUST safely fall back to 'Trúc Ly', NEVER 'Adam bựa'
    resolved, vid = mastering._resolve_vieneu_voice(tts, "Binh")
    assert vid == "Trúc Ly"
    assert resolved == {"id": "Trúc Ly"}

    # ASCII slug match works accurately
    _, vid_slug = mastering._resolve_vieneu_voice(tts, "hai_dang")
    assert vid_slug == "Hải Đăng"

    # Explicit request for comedy voice is still honored when actually asked for
    _, vid_explicit = mastering._resolve_vieneu_voice(tts, "Adam bựa")
    assert vid_explicit == "Adam bựa"

    # Engine auto-resolution
    assert resolve_tts_engine(None, "Trúc Ly", "vi") == "vieneu"
    assert resolve_tts_engine(None, "af_heart", "en-us") == "kokoro"
    assert "Trúc Ly" == VOICE_PRESETS["vieneu"]["default_voice"]


# ---------------------------------------------------------------------------
# 3. Monotonic 0-Overlap Whisper Cues & Auto-Generated timeline_master.md
# ---------------------------------------------------------------------------


def test_compile_audio_cues_monotonic_zero_overlap_and_timeline_master(tmp_path: Path) -> None:
    pdir = tmp_path / "proj_sync"
    audio_dir = pdir / "audio"
    audio_dir.mkdir(parents=True)

    # Deliberately introduce overlapping Whisper timestamps (word 1 starts before word 0 ends)
    (audio_dir / "word_timestamps.json").write_text(
        json.dumps(
            {
                "words": [
                    {"word": "Dubai", "start": 0.10, "end": 0.60, "segment_index": 0},
                    {"word": "nhập", "start": 0.45, "end": 0.85, "segment_index": 0},
                    {"word": "cát", "start": 0.80, "end": 1.20, "segment_index": 0},
                    {"word": "Úc.", "start": 2.00, "end": 2.50, "segment_index": 1},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    segs = [
        {"index": 0, "type": "speech", "speaker": "narrator", "start_s": 0.10, "end_s": 1.20},
        {"index": 1, "type": "speech", "speaker": "narrator", "start_s": 2.00, "end_s": 2.50},
    ]
    (audio_dir / "segments_meta.json").write_text(json.dumps(segs), encoding="utf-8")
    (audio_dir / "beats.json").write_text(
        json.dumps({"bpm": 112.0, "beats": [0.5, 1.04, 1.58], "drops": [2.0], "duration_s": 60.0}),
        encoding="utf-8",
    )

    info = mastering.compile_audio_cues_ts(pdir, fps=30, segments_meta=segs)
    assert info["overlap_fixes"] == 2
    assert info["timeline_master_file"] == "timeline_master.md"
    assert info["duration_s"] == 2.5  # Anchored to speech, not 60s background music

    cues_ts = (pdir / "scenes_src" / "_cues.ts").read_text(encoding="utf-8")
    assert "CUE_WORDS" in cues_ts and "atWord" in cues_ts

    # Verify timeline_master.md exists and presents chronological track + pause + beats
    tl_md = (pdir / "timeline_master.md").read_text(encoding="utf-8")
    assert "# TIMELINE MASTER — 2.50s (75 frames @ 30fps)" in tl_md
    assert "PAUSE 0.80s" in tl_md
    assert "Dubai nhập cát" in tl_md
    assert "Music Beats & Drops" in tl_md


def test_compile_audio_cues_music_only_timeline_master(tmp_path: Path) -> None:
    pdir = tmp_path / "proj_mv"
    audio_dir = pdir / "audio"
    audio_dir.mkdir(parents=True)
    (audio_dir / "beats.json").write_text(
        json.dumps({"bpm": 128.0, "beats": [0.47, 0.94, 1.41], "drops": [1.41], "duration_s": 15.0}),
        encoding="utf-8",
    )
    info = mastering.compile_audio_cues_ts(pdir, fps=30)
    assert info["word_count"] == 0
    assert info["duration_s"] == 15.0
    tl_md = (pdir / "timeline_master.md").read_text(encoding="utf-8")
    assert "**Beats:** 3" in tl_md and "Drops:** 1.41s(f42)" in tl_md


# ---------------------------------------------------------------------------
# 4. Storyboard Board (#1..#N Wall) & Workspace CRUD / Security
# ---------------------------------------------------------------------------


def test_storyboard_board_parsing_and_rendering(tmp_path: Path) -> None:
    pdir = tmp_path / "proj_sb"
    (pdir / "assets").mkdir(parents=True)

    # Create 1 real image asset (minimal valid PNG if Pillow absent, or real Pillow image)
    real_img = pdir / "assets" / "suez_canal.jpg"
    try:
        from PIL import Image

        Image.new("RGB", (320, 180), (40, 110, 180)).save(real_img, format="JPEG")
    except ImportError:
        real_img.write_bytes(b"\xff\xd8\xff\xd9")

    (pdir / "storyboard.md").write_text(
        "# Storyboard — 3 Nút Thắt Đại Dương\n\n"
        "| # | Lời đọc | Ý đồ cảnh & Cách nối | Tư liệu |\n"
        "|---|---|---|---|\n"
        '| #1 | "Nhìn từ vũ trụ, đại dương trông như vô tận." | Mở từ quỹ đạo → lao xuống | [ĐỒ HỌA] Globe3D |\n'
        '| #2 | "Kênh đào Suez chỉ rộng vài trăm mét." | Hạ cánh Suez | [ĐÃ CÓ] `assets/suez_canal.jpg` |\n'
        '| #3 | "Rời Ai Cập, bay sang eo biển Hormuz." | Bay sang Hormuz | [CHƯA CÓ] Tìm ảnh tàu dầu Hormuz |\n',
        encoding="utf-8",
    )

    res = workspace.render_storyboard_board(pdir, page_hint=1)
    assert res["ok"] is True
    data = res["data"]
    assert data["total_scenes"] == 3
    assert data["ready_count"] == 1
    assert data["graphic_count"] == 1
    assert data["missing_count"] == 1

    # Also reachable via inspect_image_grid(path="storyboard") and runner_cli timeline_otio(action="storyboard_board")
    via_ws = workspace.handle_project_workspace(
        tmp_path, {"action": "inspect_image_grid", "project_id": "proj_sb", "path": "storyboard"}
    )
    assert via_ws["ok"] is True
    assert via_ws["data"]["total_scenes"] == 3

    via_cli = execute_tool_locally(
        "timeline_otio", {"action": "storyboard_board", "project_id": "proj_sb"}, "proj_sb", tmp_path, REPO_ROOT / "studio_seed"
    )
    assert via_cli["ok"] is True
    assert via_cli["data"]["ready_count"] == 1


def test_workspace_crud_patch_text_and_path_safety(tmp_path: Path) -> None:
    created = workspace.handle_project_workspace(tmp_path, {"action": "create", "project_id": "demo_v17"})
    assert created["ok"] is True
    assert created["data"]["dashboard"]["stage"] == "step_1_research_and_script"

    w = workspace.handle_project_workspace(
        tmp_path,
        {"action": "write_file", "project_id": "demo_v17", "path": "storyboard.md", "content": "Hello old text.\n"},
    )
    assert w["ok"] is True

    patched = workspace.handle_project_workspace(
        tmp_path,
        {
            "action": "patch_text",
            "project_id": "demo_v17",
            "path": "storyboard.md",
            "edits": [{"target": "old text", "replacement": "new text"}],
        },
    )
    assert patched["ok"] is True

    read = workspace.handle_project_workspace(
        tmp_path, {"action": "read_file", "project_id": "demo_v17", "path": "storyboard.md"}
    )
    assert "new text" in read["data"]["content"]

    # Path traversal must be rejected
    with pytest.raises(ValueError):
        workspace.safe_resolve(tmp_path, "../../etc/passwd")


# ---------------------------------------------------------------------------
# 5. Fast-Path Copy Default, SSRF Safety, OTIO, Choreography & Matrix Planner
# ---------------------------------------------------------------------------


def test_anti_banding_grain_default_false_for_lossless_copy_fastpath() -> None:
    import inspect

    sig = inspect.signature(mastering.master_video_with_profile)
    assert sig.parameters["anti_banding_grain"].default is False


def test_ssrf_and_env_sanitization() -> None:
    ok_pub, _ = net_safety.is_safe_public_http_url("https://example.com/photo.jpg")
    assert ok_pub is True
    for bad in (
        "http://127.0.0.1:8080/secret",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "http://localhost/admin",
    ):
        ok_bad, _ = net_safety.is_safe_public_http_url(bad)
        assert ok_bad is False

    sanitized = net_safety.build_sanitized_exec_env(
        {"PATH": "/usr/bin", "STUDIO_INTERNAL_SECRET": "leak", "PEXELS_API_KEY": "leak", "HOME": "/tmp"}
    )
    assert "STUDIO_INTERNAL_SECRET" not in sanitized
    assert "PEXELS_API_KEY" not in sanitized
    assert sanitized["PATH"] == "/usr/bin"


def test_aspect_resolution_otio_choreography_and_matrix_chunks(tmp_path: Path) -> None:
    assert infer_aspect_from_storyboard({"aspect": "16:9"}) == "16:9"
    assert infer_aspect_from_storyboard({"width": 1080, "height": 1920}) == "9:16"
    prof, sz = infer_default_profile_and_safe_zone({"aspect": "16:9"})
    assert prof == "youtube_1080p" and sz == "youtube_16x9"

    # Matrix chunk planner scales cleanly across 1..6 parallel CPU runners
    chunks = compute_matrix_chunks(
        [{"id": "master_01", "scene_hash": "abc123", "scene": {"id": "master_01", "duration_s": 60.0}}],
        fps=30,
        job_id="gh-test",
        max_workers=6,
        min_chunk_frames=180,
    )
    assert len(chunks) == 6
    assert chunks[0]["start_frame"] == 0
    assert chunks[-1]["end_frame"] == 1799
    for prev, cur in zip(chunks, chunks[1:], strict=False):
        assert cur["start_frame"] == prev["end_frame"] + 1

    # OTIO + choreography compile + lint_script reading storyboard.md
    pdir = tmp_path / "proj_otio"
    pdir.mkdir()
    sb: dict[str, Any] = {
        "aspect": "16:9",
        "fps": 30,
        "scenes": [{"id": "master_01", "duration_s": 10.0, "visual": {"engine": "remotion"}}],
    }
    res_otio = otio_builder.build_otio_timeline(pdir, sb, jl_cut_seconds=0.35)
    assert res_otio["ok"] is True

    ch_res = choreography.compile_choreography(
        pdir,
        {
            "beats": [{"id": "b1", "start_s": 0.0, "end_s": 5.0}],
            "sfx_events": [{"synth": "whoosh_air", "start_s": 4.8}],
            "silence_windows": [{"start_s": 4.9, "end_s": 5.2}],
        },
    )
    assert ch_res["beat_count"] == 1 and ch_res["sfx_count"] == 1

    lint = qc_gate.lint_script(sb, "", script_md='VO: Câu đầu tiên rất rõ ràng. Câu thứ hai ngắn gọn.')
    assert lint["passed"] is True

    w, h = visual_utils.resolve_dimensions("final_1080p", "16:9")
    assert (w, h) == (1920, 1080)


def test_rms_speech_bounds_timing_health_and_warnings(tmp_path: Path) -> None:
    import math

    # Build 4.0s synthetic 16kHz audio: 0.20s silence -> 3.40s active tone -> 0.40s silence (stdlib-only)
    sr = 16000
    sig = [
        0.25 * math.sin(2.0 * math.pi * 220.0 * (i / sr)) if int(0.20 * sr) <= i < int(3.60 * sr) else 0.0
        for i in range(4 * sr)
    ]
    s0, s1 = mastering._detect_speech_bounds_rms(sig, 0.0, 0.0, 4.0)
    assert 0.14 <= s0 <= 0.25
    assert 3.55 <= s1 <= 3.68

    # Simulate the exact real-world Whisper bug: 2.54s opening skip + 12 words crammed into 1.1s (~10.9 wps)
    bad_tokens = ["Nhìn", "từ", "ngoài", "quỹ", "đạo,", "đại", "dương", "phủ", "kín", "hơn", "bảy", "mươi"]
    bad_words = [
        {"word": tok, "start": round(2.54 + i * 0.09, 3), "end": round(2.54 + (i + 1) * 0.09, 3)}
        for i, tok in enumerate(bad_tokens)
    ]
    healthy, reasons = mastering._check_segment_word_timing_health(bad_words, bad_tokens, s0, s1)
    assert healthy is False
    assert any("opening_lag" in r for r in reasons)
    assert any("compressed_burst" in r for r in reasons)

    # Deterministic pause-weighted repair across active RMS bounds must pass health check cleanly
    repaired = mastering._distribute_tokens_with_pauses(bad_tokens, s0, s1, speaker="narrator", segment_index=0)
    ok_after, reasons_after = mastering._check_segment_word_timing_health(repaired, bad_tokens, s0, s1)
    assert ok_after is True, f"Unexpected health reasons after repair: {reasons_after}"
    assert repaired[0]["start"] == s0 and repaired[-1]["end"] == s1

    # Verify compile_audio_cues_ts emits timing_warnings when bad timings exist & clean when repaired
    pdir = tmp_path / "proj_warn"
    (pdir / "audio").mkdir(parents=True)
    (pdir / "audio" / "word_timestamps.json").write_text(
        json.dumps({"words": bad_words}, ensure_ascii=False), encoding="utf-8"
    )
    segs_meta = [{"index": 0, "type": "speech", "speaker": "narrator", "start_s": 0.0, "end_s": 4.0}]
    bad_cues = mastering.compile_audio_cues_ts(pdir, fps=30, segments_meta=segs_meta)
    assert len(bad_cues["timing_warnings"]) >= 1
    assert "Timing Warnings" in (pdir / "timeline_master.md").read_text(encoding="utf-8")

    (pdir / "audio" / "word_timestamps.json").write_text(
        json.dumps({"words": repaired}, ensure_ascii=False), encoding="utf-8"
    )
    clean_cues = mastering.compile_audio_cues_ts(pdir, fps=30, segments_meta=segs_meta)
    assert clean_cues["timing_warnings"] == []
    assert "Timing Check:** OK" in (pdir / "timeline_master.md").read_text(encoding="utf-8")


def test_media_bin_note_and_flexible_block_storyboard(tmp_path: Path) -> None:
    from modal_studio.engines import asset_passport

    pdir = tmp_path / "proj_flex"
    (pdir / "assets").mkdir(parents=True)
    img1 = pdir / "assets" / "ship.jpg"
    img2 = pdir / "assets" / "port.jpg"
    try:
        from PIL import Image

        Image.new("RGB", (320, 180), (20, 90, 160)).save(img1, format="JPEG")
        Image.new("RGB", (320, 180), (160, 90, 20)).save(img2, format="JPEG")
    except ImportError:
        img1.write_bytes(b"\xff\xd8\xff\xd9")
        img2.write_bytes(b"\xff\xd8\xff\xd9")

    # 1. Media Bin note persists in manifest.json & scenes_src/_assets.ts, and survives re-ingest without note
    entry = asset_passport.inspect_asset_passport(
        img1, pdir, asset_kind="image", note="00:02-00:08 drone 1 container ship on blue sea"
    )
    assert entry["note"] == "00:02-00:08 drone 1 container ship on blue sea"
    asset_passport.update_asset_manifest_and_ts(pdir, entry)
    entry_no_note = asset_passport.inspect_asset_passport(img1, pdir, asset_kind="image")
    asset_passport.update_asset_manifest_and_ts(pdir, entry_no_note)
    manifest = json.loads((pdir / "assets" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["assets"]["ship"]["note"] == "00:02-00:08 drone 1 container ship on blue sea"
    assert "readonly note?: string;" in (pdir / "scenes_src" / "_assets.ts").read_text(encoding="utf-8")

    # 2. Freeform Act/Chapter heading block storyboard with multi-asset beat + [KHÔNG LỜI] beat
    (pdir / "storyboard.md").write_text(
        "# Storyboard — Phim tài liệu linh hoạt\n\n"
        "### #1 — Mở đầu so sánh kép\n"
        "- Lời đọc: So sánh hai cảng cùng lúc trên màn hình.\n"
        "- Ý đồ: Chia đôi màn hình chạy đồng thời 2 góc nhìn.\n"
        "- Tư liệu: [ĐÃ CÓ] `assets/ship.jpg` + `assets/port.jpg`\n\n"
        "### #2 — Khoảng thở điện ảnh\n"
        "- Lời đọc: [KHÔNG LỜI]\n"
        "- Ý đồ: Quả cầu vệ tinh ban ngày zoom chậm.\n"
        "- Tư liệu: [ĐỒ HỌA] MapLibre globe satellite\n",
        encoding="utf-8",
    )
    res = workspace.render_storyboard_board(pdir, page_hint=1)
    assert res["ok"] is True
    data = res["data"]
    assert data["total_scenes"] == 2
    assert data["ready_count"] == 1
    assert data["graphic_count"] == 1
    assert data["scenes"][0]["matched_assets"] == ["assets/ship.jpg", "assets/port.jpg"]


def test_v18_punctuation_merge_maplibre_detection_and_broadcast_invariants(tmp_path: Path) -> None:
    from modal_studio.workers import studio_visual

    # 1. Standalone punctuation tokens ('—', '–', ':') attach to preceding word instead of stealing spoken duration
    merged = mastering._merge_standalone_punctuation_tokens(
        ["tại", "Hà", "Lan", "—", "nơi", "đặt", "trụ", "sở", ":", "ASML."]
    )
    assert merged == ["tại", "Hà", "Lan —", "nơi", "đặt", "trụ", "sở:", "ASML."]

    raw_whisper = [
        {"word": "tại", "start": 0.10, "end": 0.30, "prob": 0.99},
        {"word": "Hà", "start": 0.30, "end": 0.55, "prob": 0.99},
        {"word": "Lan", "start": 0.55, "end": 0.85, "prob": 0.99},
        {"word": "nơi", "start": 1.10, "end": 1.35, "prob": 0.99},
        {"word": "đặt", "start": 1.35, "end": 1.60, "prob": 0.99},
    ]
    rec, ok = mastering.reconcile_words_with_script(raw_whisper, "tại Hà Lan — nơi đặt")
    assert ok is True
    assert [w["word"] for w in rec] == ["tại", "Hà", "Lan —", "nơi", "đặt"]
    assert all(w["word"].strip() != "—" for w in rec)

    # 2. Auto MapLibre detection locks concurrency=1 only when DeterministicMap/maplibre-gl is used
    p_globe = tmp_path / "proj_globe3d"
    (p_globe / "scenes_src").mkdir(parents=True)
    (p_globe / "scenes_src" / "master_01.tsx").write_text(
        'import { Globe3DStage } from "@primitives";\nexport const Scene = () => null;\n',
        encoding="utf-8",
    )
    assert studio_visual._project_uses_maplibre(p_globe) is False

    p_map = tmp_path / "proj_maplibre"
    (p_map / "scenes_src").mkdir(parents=True)
    (p_map / "scenes_src" / "master_01.tsx").write_text(
        'import { DeterministicMap } from "@primitives";\nexport const Scene = () => null;\n',
        encoding="utf-8",
    )
    assert studio_visual._project_uses_maplibre(p_map) is True

    # 3. Verify v18.0 key invariants in primitives & unified SKILL.md
    globe_src = (REPO_ROOT / "modal_studio" / "remotion_base" / "src" / "primitives" / "Globe3D.tsx").read_text(
        encoding="utf-8"
    )
    assert "compositeBordersOverTexture" in globe_src and "showCountryBorders" in globe_src

    cap_src = (REPO_ROOT / "modal_studio" / "remotion_base" / "src" / "primitives" / "SyncedCaptions.tsx").read_text(
        encoding="utf-8"
    )
    assert 'export type CaptionMode = "broadcast" | "karaoke"' in cap_src
    assert 'variant === "kinetic" ? "karaoke" : "broadcast"' in cap_src

    skill_src = (REPO_ROOT / "studio_seed" / "skills" / "oneall-studio" / "SKILL.md").read_text(encoding="utf-8")
    assert len(skill_src.splitlines()) <= 75
    assert "Deep Research & Real Evidence First" in skill_src
    assert "workstation_tools.md" in skill_src

    ref_src = (
        REPO_ROOT / "studio_seed" / "skills" / "oneall-studio" / "references" / "workstation_tools.md"
    ).read_text(encoding="utf-8")
    assert "Globe3DStage" in ref_src
    assert "Callout3D" in ref_src
    assert "Be Vietnam Pro" in ref_src


def test_v19_correct_by_construction_helpers_and_ttl(tmp_path: Path) -> None:
    from modal_studio.engines import asset_passport

    # 1. Scoped cue helpers (atWordInSeg / atWordInRange) generated in scenes_src/_cues.ts
    pdir = tmp_path / "proj_v19"
    (pdir / "audio").mkdir(parents=True)
    words = [
        {"word": "Nghịch", "start": 1.0, "end": 1.3},
        {"word": "lý", "start": 1.3, "end": 1.6},
        {"word": "Nghịch", "start": 20.0, "end": 20.3},
        {"word": "lý", "start": 20.3, "end": 20.6},
    ]
    segs = [
        {"index": 0, "type": "speech", "start": 0.0, "end": 5.0, "text": "Nghịch lý đầu tiên"},
        {"index": 1, "type": "speech", "start": 19.0, "end": 25.0, "text": "Nghịch lý thứ hai"},
    ]
    (pdir / "audio" / "word_timestamps.json").write_text(
        json.dumps({"words": words, "duration_s": 26.0}, ensure_ascii=False), encoding="utf-8"
    )
    res_cues = mastering.compile_audio_cues_ts(pdir, fps=30, segments_meta=segs)
    assert res_cues["word_count"] == 4
    cues_ts = (pdir / "scenes_src" / "_cues.ts").read_text(encoding="utf-8")
    assert "export function atWordInRange(" in cues_ts
    assert "export function atWordInSeg(" in cues_ts

    # 2. Normalized focus_uv / subject_uv & mapUvToRect emitted in scenes_src/_assets.ts
    asset_passport.update_asset_manifest_and_ts(
        pdir,
        {
            "key": "press_card",
            "filename": "press_card.png",
            "kind": "image",
            "rel_path": "assets/press_card.png",
            "static_path": "press_card.png",
            "size_bytes": 12345,
            "width": 2560,
            "height": 3200,
            "subject_bbox": [0.1, 0.2, 0.9, 0.8],
            "focus_bbox": [440, 898, 1680, 157],
        },
    )
    assets_ts = (pdir / "scenes_src" / "_assets.ts").read_text(encoding="utf-8")
    assert "export function mapUvToRect(" in assets_ts
    manifest = json.loads((pdir / "assets" / "manifest.json").read_text(encoding="utf-8"))
    fuv = manifest["assets"]["press_card"]["focus_uv"]
    assert abs(fuv[0] - (440 / 2560)) < 0.002
    assert abs(fuv[1] - (898 / 3200)) < 0.002
    assert abs(fuv[2] - ((440 + 1680) / 2560)) < 0.002

    # 3. Primitives & Worker 7-day published output TTL
    c3d_src = (REPO_ROOT / "modal_studio" / "remotion_base" / "src" / "primitives" / "Cinema3D.tsx").read_text(
        encoding="utf-8"
    )
    for sym in ("export function resolveCameraFrame(", "export const Callout3D", "export const StudioLighting3D", "export const GLBModel3D", "export const FilmFinish"):
        assert sym in c3d_src

    globe_src = (REPO_ROOT / "modal_studio" / "remotion_base" / "src" / "primitives" / "Globe3D.tsx").read_text(
        encoding="utf-8"
    )
    assert "singlePassAtmosphere" in globe_src and "safeMarginPx" in globe_src

    mcp_src = (REPO_ROOT / "gateway" / "src" / "mcp_server.ts").read_text(encoding="utf-8")
    assert "604800" in mcp_src



