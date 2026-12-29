"""Pure-Python helpers for Scene SHA-256 Cache, batching, and resolution presets."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

RESOLUTION_MAP: dict[str, tuple[int, int]] = {
    "draft_480p_9x16": (480, 854),
    "draft_480p_16x9": (854, 480),
    "draft_480p_21x9": (1138, 480),
    "draft_480p_1x1": (480, 480),
    "draft_480p_4x5": (480, 600),
    "540p_9x16": (540, 960),
    "540p_16x9": (960, 540),
    "540p_21x9": (1280, 540),
    "540p_1x1": (540, 540),
    "540p_4x5": (540, 675),
    "720p_9x16": (720, 1280),
    "720p_16x9": (1280, 720),
    "720p_21x9": (1706, 720),
    "720p_1x1": (720, 720),
    "720p_4x5": (720, 900),
    "final_1080p_9x16": (1080, 1920),
    "final_1080p_16x9": (1920, 1080),
    "final_1080p_21x9": (2560, 1080),
    "final_1080p_1x1": (1080, 1080),
    "final_1080p_4x5": (1080, 1350),
    "4k_9x16": (2160, 3840),
    "4k_16x9": (3840, 2160),
    "4k_21x9": (3840, 1620),
    "4k_1x1": (2160, 2160),
    "4k_4x5": (2160, 2700),
}


def resolve_dimensions(resolution: str, aspect: str = "9:16") -> tuple[int, int]:
    """Return (width, height) matching a preset resolution and aspect ratio."""
    norm = str(aspect or "9:16").lower().strip()
    if norm in ("21:9", "21x9", "cinema_21x9", "ultrawide", "2.39:1"):
        orient = "21x9"
    elif norm in ("16:9", "landscape", "16x9"):
        orient = "16x9"
    elif norm in ("1:1", "square", "1x1", "square_1x1"):
        orient = "1x1"
    elif norm in ("4:5", "4x5", "portrait_4x5"):
        orient = "4x5"
    else:
        orient = "9x16"
    key = f"{resolution}_{orient}"
    return RESOLUTION_MAP.get(key, RESOLUTION_MAP[f"draft_480p_{orient}"])


def resolve_logical_and_scale(resolution: str, aspect: str = "9:16") -> tuple[int, int, float]:
    """Return (logical_w, logical_h, scale) keeping 1080p coordinates pixel-identical across preview/draft/4k."""
    logical_w, logical_h = resolve_dimensions("final_1080p", aspect)
    out_w, _out_h = resolve_dimensions(resolution, aspect)
    scale = round(out_w / logical_w, 4)
    return logical_w, logical_h, scale


def compute_shared_modules_digest(scenes_dir: Path) -> str:
    """Hash all shared _-prefixed files and nested helper modules inside scenes_src/."""
    if not scenes_dir.exists():
        return ""
    exts = {".ts", ".tsx", ".json", ".glsl", ".css"}
    shared_files: list[Path] = []
    for p in sorted(scenes_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in exts:
            continue
        rel = p.relative_to(scenes_dir)
        is_shared = rel.parts[0].startswith("_") or len(rel.parts) > 1 or p.name.endswith(".ts")
        if is_shared:
            shared_files.append(p)
    if not shared_files:
        return ""
    h = hashlib.sha256()
    for p in shared_files:
        h.update(p.relative_to(scenes_dir).as_posix().encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:16]


def compute_oneshot_chunk_count(duration_s: float) -> int:
    """Compute adaptive parallel CPU chunk count (4..8)."""
    dur = max(1.0, float(duration_s))
    return min(8, max(4, math.ceil(dur / 8.0)))


def compute_scene_hash(
    scene_spec: dict[str, Any],
    design_tokens: dict[str, Any],
    scene_tsx_source: str,
    resolution: str,
    engine: str = "remotion",
    shared_digest: str = "",
) -> str:
    """Compute deterministic 16-hex SHA-256 hash for Scene SHA-256 Cache."""
    payload: dict[str, Any] = {
        "scene": scene_spec,
        "design_tokens": design_tokens,
        "tsx": scene_tsx_source,
        "resolution": resolution,
        "engine": engine,
    }
    if shared_digest:
        payload["shared"] = shared_digest
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def build_scene_batches(
    items: list[dict[str, Any]],
    max_containers: int = 4,
    min_per_batch: int = 2,
    max_per_batch: int = 4,
) -> list[list[dict[str, Any]]]:
    """Group scenes into 2-4 scenes/container (up to max_containers) to amortize Chromium startup."""
    if not items:
        return []
    n = len(items)
    if n <= max_per_batch:
        return [items]
    batch_size = max(min_per_batch, min(max_per_batch, (n + max_containers - 1) // max_containers))
    return [items[i : i + batch_size] for i in range(0, n, batch_size)]


def grid_label(col: int, row: int) -> str:
    """Return Visual Anchor Grid label like A1..D4 or A1..F6."""
    return f"{chr(ord('A') + col)}{row + 1}"
