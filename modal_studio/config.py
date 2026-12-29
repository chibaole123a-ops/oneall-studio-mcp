"""Shared studio constants, Exact 2026 Safe Zones, Delivery Profiles, and cost estimator."""

from __future__ import annotations

import os
from typing import Any

APP_NAME = "oneall-studio"
PROJECTS_VOL_NAME = "oneall-studio-projects"
BRAIN_VOL_NAME = "oneall-studio-brain"
SECRET_NAME = "oneall-studio-secrets"

PROJECTS_MOUNT = os.environ.get("ONEALL_PROJECTS_DIR", "/vol/projects")
BRAIN_MOUNT = os.environ.get("ONEALL_BRAIN_DIR", "/vol/brain")

# Modal Starter 1x list-price approximations (USD per second) for Budget Guard estimation.
MODAL_CPU_PER_CORE_SEC = 0.0000131
MODAL_MEM_PER_GIB_SEC = 0.00000222


def infer_aspect_from_storyboard(sb: dict[str, Any] | None = None) -> str:
    """Infer canonical aspect ratio ('21:9'|'16:9'|'1:1'|'4:5'|'9:16') from storyboard aspect, delivery_profile, or width/height."""
    sb = sb if isinstance(sb, dict) else {}
    raw_aspect = str(sb.get("aspect") or "").strip().lower()
    if raw_aspect in ("21:9", "21x9", "cinema_21x9", "ultrawide", "2.39:1"):
        return "21:9"
    if raw_aspect in ("16:9", "16x9", "landscape"):
        return "16:9"
    if raw_aspect in ("1:1", "1x1", "square", "square_1x1"):
        return "1:1"
    if raw_aspect in ("4:5", "4x5", "portrait_4x5"):
        return "4:5"
    if raw_aspect in ("9:16", "9x16", "portrait"):
        return "9:16"

    raw_profile = str(sb.get("delivery_profile") or "").strip().lower()
    if raw_profile == "cinema_21x9":
        return "21:9"
    if raw_profile in ("youtube_1080p", "youtube_4k", "broadcast_ebu"):
        return "16:9"
    if raw_profile == "square_1x1":
        return "1:1"
    if raw_profile == "portrait_4x5":
        return "4:5"
    if raw_profile == "social_9x16":
        return "9:16"

    w = int(sb.get("width") or 0)
    h = int(sb.get("height") or 0)
    if w > 0 and h > 0:
        ratio = w / float(h)
        if ratio >= 2.1:
            return "21:9"
        if ratio >= 1.5:
            return "16:9"
        if 0.9 <= ratio <= 1.1:
            return "1:1"
        if 0.72 <= ratio < 0.9:
            return "4:5"
        return "9:16"
    return "9:16"


def resolve_tts_engine(
    engine: str | None = None,
    voice: str | None = None,
    lang: str | None = None,
) -> str:
    """Resolve TTS engine ('vieneu' vs 'kokoro'): honor explicit engine, else auto-detect Kokoro voices/non-VI langs."""
    eng = str(engine or "").strip().lower()
    if eng in ("vieneu", "kokoro"):
        return eng
    v = str(voice or "").strip().lower()
    kokoro_ids = {str(p["id"]).lower() for p in VOICE_PRESETS.get("kokoro", {}).get("presets", [])}
    kokoro_prefixes = (
        "af_", "am_", "bf_", "bm_", "ef_", "em_", "ff_",
        "hf_", "hm_", "if_", "im_", "jf_", "jm_", "pf_", "pm_", "zf_", "zm_",
    )
    if v and (v in kokoro_ids or v.startswith(kokoro_prefixes)):
        return "kokoro"
    ln = str(lang or "").strip().lower()
    if ln and not ln.startswith("vi"):
        return "kokoro"
    return "vieneu"


def infer_default_profile_and_safe_zone(
    sb: dict[str, Any] | None = None,
    delivery_profile: str | None = None,
    safe_zone: str | None = None,
) -> tuple[str, str]:
    """Resolve delivery_profile & safe_zone without overriding non-9:16 projects declared in storyboard.json."""
    sb = sb if isinstance(sb, dict) else {}
    raw_profile = str(delivery_profile or sb.get("delivery_profile") or "").strip()
    raw_sz = str(safe_zone or sb.get("safe_zone") or "").strip()
    aspect = infer_aspect_from_storyboard(sb)

    aspect_defaults: dict[str, tuple[str, str]] = {
        "21:9": ("cinema_21x9", "cinema_21x9"),
        "16:9": ("youtube_1080p", "youtube_16x9"),
        "1:1": ("square_1x1", "square_1x1"),
        "4:5": ("portrait_4x5", "portrait_4x5"),
        "9:16": ("social_9x16", "universal_9x16"),
    }
    profile_to_sz: dict[str, str] = {
        "cinema_21x9": "cinema_21x9",
        "youtube_1080p": "youtube_16x9",
        "youtube_4k": "youtube_16x9",
        "broadcast_ebu": "youtube_16x9",
        "square_1x1": "square_1x1",
        "portrait_4x5": "portrait_4x5",
        "social_9x16": "universal_9x16",
    }
    def_prof, def_sz = aspect_defaults.get(aspect, ("social_9x16", "universal_9x16"))
    resolved_prof = raw_profile if raw_profile in DELIVERY_PROFILES else def_prof
    if raw_sz in SAFE_ZONES:
        resolved_sz = raw_sz
    else:
        resolved_sz = profile_to_sz.get(resolved_prof, def_sz)
    return resolved_prof, resolved_sz

REMOTION_GL = "swangle"
CHROMIUM_FLAGS = [
    "--disable-dev-shm-usage",
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--js-flags=--max-old-space-size=4096",
]

SAFE_ZONES: dict[str, dict[str, int]] = {
    "universal_9x16": {
        "width": 1080,
        "height": 1920,
        "top": 130,
        "bottom": 280,
        "left": 56,
        "right": 56,
    },
    "tiktok_9x16": {
        "width": 1080,
        "height": 1920,
        "top": 140,
        "bottom": 320,
        "left": 64,
        "right": 64,
    },
    "reels_9x16": {
        "width": 1080,
        "height": 1920,
        "top": 130,
        "bottom": 280,
        "left": 56,
        "right": 56,
    },
    "shorts_9x16": {
        "width": 1080,
        "height": 1920,
        "top": 120,
        "bottom": 260,
        "left": 56,
        "right": 56,
    },
    "clean_9x16": {
        "width": 1080,
        "height": 1920,
        "top": 64,
        "bottom": 72,
        "left": 48,
        "right": 48,
    },
    "youtube_16x9": {
        "width": 1920,
        "height": 1080,
        "top": 48,
        "bottom": 48,
        "left": 72,
        "right": 72,
    },
    "cinema_21x9": {
        "width": 2560,
        "height": 1080,
        "top": 48,
        "bottom": 48,
        "left": 96,
        "right": 96,
    },
    "square_1x1": {
        "width": 1080,
        "height": 1080,
        "top": 60,
        "bottom": 60,
        "left": 60,
        "right": 60,
    },
    "portrait_4x5": {
        "width": 1080,
        "height": 1350,
        "top": 72,
        "bottom": 96,
        "left": 56,
        "right": 56,
    },
}

DELIVERY_PROFILES: dict[str, dict[str, Any]] = {
    "social_9x16": {
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "crf": 19,
        "video_bitrate": "9M",
        "max_rate": "10M",
        "buf_size": "20M",
        "target_lufs": -14.0,
        "lufs_min": -15.5,
        "lufs_max": -13.0,
        "true_peak_max": -1.0,
        "gop_factor": 0.5,
    },
    "square_1x1": {
        "width": 1080,
        "height": 1080,
        "fps": 30,
        "crf": 19,
        "video_bitrate": "8M",
        "max_rate": "10M",
        "buf_size": "16M",
        "target_lufs": -14.0,
        "lufs_min": -15.5,
        "lufs_max": -13.0,
        "true_peak_max": -1.0,
        "gop_factor": 0.5,
    },
    "portrait_4x5": {
        "width": 1080,
        "height": 1350,
        "fps": 30,
        "crf": 19,
        "video_bitrate": "8.5M",
        "max_rate": "11M",
        "buf_size": "17M",
        "target_lufs": -14.0,
        "lufs_min": -15.5,
        "lufs_max": -13.0,
        "true_peak_max": -1.0,
        "gop_factor": 0.5,
    },
    "youtube_1080p": {
        "width": 1920,
        "height": 1080,
        "fps": 30,
        "crf": 19,
        "video_bitrate": "10M",
        "max_rate": "12M",
        "buf_size": "20M",
        "target_lufs": -14.0,
        "lufs_min": -15.5,
        "lufs_max": -13.0,
        "true_peak_max": -1.0,
        "gop_factor": 0.5,
    },
    "youtube_4k": {
        "width": 3840,
        "height": 2160,
        "fps": 30,
        "crf": 18,
        "video_bitrate": "38M",
        "max_rate": "45M",
        "buf_size": "70M",
        "target_lufs": -14.0,
        "lufs_min": -15.5,
        "lufs_max": -13.0,
        "true_peak_max": -1.0,
        "gop_factor": 0.5,
    },
    "cinema_21x9": {
        "width": 2560,
        "height": 1080,
        "fps": 24,
        "crf": 18,
        "video_bitrate": "14M",
        "max_rate": "18M",
        "buf_size": "28M",
        "target_lufs": -14.0,
        "lufs_min": -15.5,
        "lufs_max": -13.0,
        "true_peak_max": -1.0,
        "gop_factor": 0.5,
    },
    "broadcast_ebu": {
        "width": 1920,
        "height": 1080,
        "fps": 25,
        "crf": 19,
        "video_bitrate": "18M",
        "max_rate": "25M",
        "buf_size": "36M",
        "target_lufs": -23.0,
        "lufs_min": -23.5,
        "lufs_max": -22.5,
        "true_peak_max": -1.0,
        "gop_factor": 0.5,
    },
}

VOICE_PRESETS: dict[str, dict[str, Any]] = {
    "vieneu": {
        "sample_rate_hz": 48000,
        "default_voice": "Trúc Ly",
        "notes": (
            "Torch-free ONNX Vietnamese TTS with native English-Vietnamese code-switching "
            "(keep English words as-is; reserve display_script for rare 3rd-language words). "
            "All 25 VieNeu presets are accepted by exact name or ASCII slug (e.g. 'truc_ly' -> 'Trúc Ly'). "
            "Prefer tier='recommended' voices at natural speed=1.0 for modern documentaries/explainers/commercials; "
            "reserve tier='specialty' voices (slow audiobook/solemn or comedy) only when the genre calls for them. "
            "Supports 3-5s instant voice cloning via ref_audio_path/ref_text."
        ),
        "presets": [
            {"id": "Trúc Ly", "label": "Trúc Ly (Nữ · Bắc · Tự nhiên, ổn định nhất, default)", "lang": "vi", "tier": "recommended", "best_for": "documentary, explainer, lifestyle, editorial"},
            {"id": "Hải Đăng", "label": "Hải Đăng (Nam · Bắc · Thuyết minh hiện đại, rõ nét)", "lang": "vi", "tier": "recommended", "best_for": "documentary, tech, science, explainer"},
            {"id": "Ngọc Huyền", "label": "Ngọc Huyền (Nữ · Bắc · Tự nhiên, truyền cảm)", "lang": "vi", "tier": "recommended", "best_for": "storytelling, documentary, brand, cultural"},
            {"id": "Mai Anh", "label": "Mai Anh (Nữ · Bắc · Tin tức sắc nét)", "lang": "vi", "tier": "recommended", "best_for": "news, finance, analysis, Vox-style"},
            {"id": "Minh Đức", "label": "Minh Đức (Nam · Bắc · Tin tức, điềm tĩnh)", "lang": "vi", "tier": "recommended", "best_for": "news, geopolitics, documentary, business"},
            {"id": "Minh Triết", "label": "Minh Triết (Nam · Nam · Tin tức, hiện đại)", "lang": "vi", "tier": "recommended", "best_for": "explainer, news, tech, Southern audience"},
            {"id": "Thùy Dung", "label": "Thùy Dung (Nữ · Nam · Tin tức, sáng rõ)", "lang": "vi", "tier": "recommended", "best_for": "news, lifestyle, commercial, Southern audience"},
            {"id": "Quang Sơn", "label": "Quang Sơn (Nam · Trung · Tự nhiên)", "lang": "vi", "tier": "recommended", "best_for": "storytelling, travel, regional"},
            {"id": "Ngọc Trân", "label": "Ngọc Trân (Nữ · Trung · Tự nhiên)", "lang": "vi", "tier": "recommended", "best_for": "storytelling, travel, regional"},
            {"id": "Thái Sơn", "label": "Thái Sơn (Nam · Nam · Kể chuyện ấm)", "lang": "vi", "tier": "recommended", "best_for": "storytelling, podcast, Southern audience"},
            {"id": "Thiện Minh", "label": "Thiện Minh (Nam · Bắc · Kể chuyện chậm/sách nói)", "lang": "vi", "tier": "specialty", "best_for": "audiobook, calm bedtime/historical recitation (avoid for brisk modern shorts)"},
            {"id": "Thiền Tâm Đức", "label": "Thiền Tâm Đức (Nam · Bắc · Trầm chậm/triết lý)", "lang": "vi", "tier": "specialty", "best_for": "meditation, philosophy, solemn poetry"},
            {"id": "Adam bựa", "label": "Adam bựa (Nam · Bắc · Năng động/hài hước)", "lang": "vi", "tier": "specialty", "best_for": "comedy, meme, playful entertainment"},
        ],
    },
    "kokoro": {
        "sample_rate_hz": 48000,
        "default_voice": "af_heart",
        "notes": (
            "Torch-free Kokoro-82M ONNX multilingual TTS (Apache 2.0). "
            "Use for pure English, Japanese, Chinese, French, Spanish, Hindi, Italian, or Portuguese."
        ),
        "langs": ["en-us", "en-gb", "ja", "zh", "fr-fr", "es", "hi", "it", "pt-br"],
        "presets": [
            {"id": "af_heart", "label": "Heart (US Female, warm narrator)", "lang": "en-us"},
            {"id": "af_sarah", "label": "Sarah (US Female, crisp studio)", "lang": "en-us"},
            {"id": "am_michael", "label": "Michael (US Male, documentary)", "lang": "en-us"},
            {"id": "am_adam", "label": "Adam (US Male, energetic)", "lang": "en-us"},
            {"id": "bf_emma", "label": "Emma (UK Female, editorial)", "lang": "en-gb"},
            {"id": "bm_george", "label": "George (UK Male, classic)", "lang": "en-gb"},
        ],
    },
}

ALLOWED_FPS = (24, 25, 30, 60)


def estimate_cost_usd(
    cpu_cores: float,
    mem_gib: float,
    elapsed_s: float,
    sandbox: bool = False,
) -> float:
    """Estimate Modal CPU/RAM/Sandbox cost in USD rounded to 6 decimal places."""
    if elapsed_s <= 0:
        return 0.0
    cpu_mem_rate = max(0.0, cpu_cores) * MODAL_CPU_PER_CORE_SEC + max(0.0, mem_gib) * MODAL_MEM_PER_GIB_SEC
    if sandbox:
        # Modal bills Sandbox CPU/RAM at 3x non-preemptible rate.
        cpu_mem_rate *= 3.0
    return round(cpu_mem_rate * elapsed_s, 6)
