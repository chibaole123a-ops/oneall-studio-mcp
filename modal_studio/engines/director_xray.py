"""Director's X-Ray Monitor (v10.0): Torch-free per-frame optical saliency, clutter, palette cohesion, and video motion/AV-sync diagnostics."""

from __future__ import annotations

import base64
import io
import json
import math
import re
from pathlib import Path
from typing import Any

_HEX_COLOR_RE = re.compile(r"#([0-9a-fA-F]{6})\b")
_GRID_CELL_RE = re.compile(r"^\s*([A-Fa-f])\s*([1-6])\s*$")


def parse_grid_cell(cell: str, grid_size: str = "4x4") -> tuple[int, int] | None:
    """Parse an Anchor Grid cell label ('A1'..'D4' or 'A1'..'F6') into (col, row)."""
    m = _GRID_CELL_RE.match(str(cell or ""))
    if not m:
        return None
    n = 6 if grid_size == "6x6" else 4
    col = ord(m.group(1).upper()) - 65
    row = int(m.group(2)) - 1
    if not (0 <= col < n and 0 <= row < n):
        return None
    return col, row


def grid_cell_distance(cell_a: str, cell_b: str, grid_size: str = "4x4") -> float | None:
    """Euclidean distance between two grid cells on 4x4 or 6x6 Anchor Grid."""
    a = parse_grid_cell(cell_a, grid_size)
    b = parse_grid_cell(cell_b, grid_size)
    if a is None or b is None:
        return None
    return round(math.hypot(a[0] - b[0], a[1] - b[1]), 2)


def _xy_norm_to_grid_cell(x: float, y: float, grid_size: str = "4x4") -> str:
    n = 6 if grid_size == "6x6" else 4
    col = max(0, min(n - 1, int(x * n)))
    row = max(0, min(n - 1, int(y * n)))
    return f"{chr(65 + col)}{row + 1}"


def extract_palette_hexes(design_tokens: dict[str, Any] | None) -> list[tuple[int, int, int]]:
    """Recursively collect unique #RRGGBB colors defined in design_tokens.json."""
    if not isinstance(design_tokens, dict):
        return []
    seen: set[str] = set()
    out: list[tuple[int, int, int]] = []

    def _walk(node: Any) -> None:
        if isinstance(node, str):
            for hx in _HEX_COLOR_RE.findall(node):
                low = hx.lower()
                if low not in seen:
                    seen.add(low)
                    out.append((int(low[0:2], 16), int(low[2:4], 16), int(low[4:6], 16)))
        elif isinstance(node, dict):
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)

    _walk(design_tokens)
    return out[:24]


def redmean_rgb_distance(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    """Perceptually weighted Redmean RGB distance (0..~765)."""
    rmean = 0.5 * (c1[0] + c2[0])
    dr = c1[0] - c2[0]
    dg = c1[1] - c2[1]
    db = c1[2] - c2[2]
    return math.sqrt((2.0 + rmean / 256.0) * dr * dr + 4.0 * dg * dg + (2.0 + (255.0 - rmean) / 256.0) * db * db)


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{max(0, min(255, int(rgb[0]))):02x}{max(0, min(255, int(rgb[1]))):02x}{max(0, min(255, int(rgb[2]))):02x}"


def _box_blur_2d(arr: Any, radius: int) -> Any:
    """Fast pure-NumPy separable box blur using cumulative sums (zero scipy dependency)."""
    import numpy as np

    r = max(1, int(radius))
    out = arr.astype(np.float32)
    for axis in (0, 1):
        pad_width = [(r, r) if ax == axis else (0, 0) for ax in range(2)]
        padded = np.pad(out, pad_width, mode="edge")
        csum = np.cumsum(padded, axis=axis)
        zero_shape = list(padded.shape)
        zero_shape[axis] = 1
        csum = np.concatenate([np.zeros(zero_shape, dtype=np.float32), csum], axis=axis)
        win = 2 * r + 1
        if axis == 0:
            out = (csum[win:, :] - csum[:-win, :]) / float(win)
        else:
            out = (csum[:, win:] - csum[:, :-win]) / float(win)
    return out


def _compute_saliency_map(rgb_f: Any) -> Any:
    """Blend 50% 2D-FFT Spectral Residual saliency + 50% multi-scale center-surround contrast."""
    import numpy as np

    luma = 0.2126 * rgb_f[..., 0] + 0.7152 * rgb_f[..., 1] + 0.0722 * rgb_f[..., 2]
    # 1. Spectral Residual (Hou & Zhang, pure NumPy FFT)
    fft = np.fft.fft2(luma)
    mag = np.abs(fft) + 1e-6
    log_amp = np.log(mag)
    phase = np.angle(fft)
    sr = log_amp - _box_blur_2d(log_amp, 2)
    recon = np.abs(np.fft.ifft2(np.exp(sr + 1j * phase))) ** 2
    sr_map = _box_blur_2d(recon, 6)
    sr_max = float(np.max(sr_map))
    if sr_max > 1e-6:
        sr_map = (sr_map - float(np.min(sr_map))) / max(1e-6, sr_max - float(np.min(sr_map)))

    # 2. Multi-scale center-surround luminance + chrominance contrast
    rg = rgb_f[..., 0] - rgb_f[..., 1]
    by = 0.5 * (rgb_f[..., 0] + rgb_f[..., 1]) - rgb_f[..., 2]
    cs_luma = np.abs(_box_blur_2d(luma, 3) - _box_blur_2d(luma, 16))
    cs_col = np.abs(_box_blur_2d(rg, 3) - _box_blur_2d(rg, 16)) + np.abs(
        _box_blur_2d(by, 3) - _box_blur_2d(by, 16)
    )
    cs_map = cs_luma + 0.65 * cs_col
    cs_map = _box_blur_2d(cs_map, 5)
    cs_min, cs_max = float(np.min(cs_map)), float(np.max(cs_map))
    if cs_max > cs_min + 1e-6:
        cs_map = (cs_map - cs_min) / (cs_max - cs_min)
    else:
        cs_map = np.zeros_like(luma)

    blended = 0.5 * sr_map + 0.5 * cs_map
    bmin, bmax = float(np.min(blended)), float(np.max(blended))
    if bmax > bmin + 1e-6:
        blended = (blended - bmin) / (bmax - bmin)
    return blended.astype(np.float32)


def _extract_dominant_hexes(rgb_u8: Any, k: int = 3) -> list[str]:
    """Quantize pixels lightly (16-step bins) to return top dominant hex colors fast."""
    import numpy as np

    flat = rgb_u8.reshape(-1, 3)
    if flat.shape[0] > 4000:
        flat = flat[:: max(1, flat.shape[0] // 4000)]
    q = (flat // 24) * 24 + 12
    q = np.clip(q, 0, 255)
    keys = (q[:, 0].astype(np.int32) << 16) | (q[:, 1].astype(np.int32) << 8) | q[:, 2].astype(np.int32)
    vals, counts = np.unique(keys, return_counts=True)
    order = np.argsort(counts)[::-1][:k]
    return [_rgb_to_hex(((int(v) >> 16) & 255, (int(v) >> 8) & 255, int(v) & 255)) for v in vals[order]]


def analyze_frame_xray(
    image_path: Path,
    design_tokens: dict[str, Any] | None = None,
    safe_zone: str = "universal_9x16",
    grid_size: str = "4x4",
    return_saliency: bool = False,
) -> dict[str, Any]:
    """Run non-blocking optical X-Ray analysis on a single rendered frame (NumPy + Pillow only)."""
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        return {"skipped": True, "reason": "numpy/pillow not installed"}

    if not image_path.exists():
        return {"skipped": True, "reason": f"image not found: {image_path}"}

    im = Image.open(image_path).convert("RGB")
    orig_w, orig_h = im.size
    max_dim = 240
    scale = min(1.0, max_dim / float(max(1, orig_w, orig_h)))
    sw = max(24, int(round(orig_w * scale)))
    sh = max(24, int(round(orig_h * scale)))
    small = np.asarray(im.resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)
    luma = 0.2126 * small[..., 0] + 0.7152 * small[..., 1] + 0.0722 * small[..., 2]

    # 1. Squint-Test Saliency & Focal Clarity
    sal = _compute_saliency_map(small)
    peak_idx = int(np.argmax(sal))
    py, px = divmod(peak_idx, sw)
    # Weighted centroid around strong saliency (>= 0.65) for stable focal marker
    hot = np.where(sal >= 0.65, sal, 0.0)
    hot_sum = float(np.sum(hot))
    if hot_sum > 1e-4:
        yy, xx = np.mgrid[0:sh, 0:sw]
        fx = float(np.sum(xx * hot) / hot_sum) / max(1.0, sw - 1.0)
        fy = float(np.sum(yy * hot) / hot_sum) / max(1.0, sh - 1.0)
    else:
        fx = px / max(1.0, sw - 1.0)
        fy = py / max(1.0, sh - 1.0)

    p98 = float(np.percentile(sal, 98))
    mean_sal = float(np.mean(sal))
    top_area_ratio = float(np.mean(sal >= 0.50))
    # Clear single hero: high peak-to-mean ratio + concentrated salient region (not smeared everywhere)
    concentration = max(0.0, 1.0 - min(1.0, top_area_ratio * 2.2))
    peak_contrast = max(0.0, min(1.0, (p98 - mean_sal - 0.12) / 0.58))
    squint_focus_score = round(max(0.0, min(100.0, 100.0 * (0.55 * peak_contrast + 0.45 * concentration))), 1)
    focal_cell = _xy_norm_to_grid_cell(fx, fy, grid_size=grid_size)

    # 2. Visual Clutter & Breathing Room (Sobel gradient magnitude)
    pad = np.pad(luma, 1, mode="edge")
    gx = (
        (pad[:-2, 2:] + 2.0 * pad[1:-1, 2:] + pad[2:, 2:])
        - (pad[:-2, :-2] + 2.0 * pad[1:-1, :-2] + pad[2:, :-2])
    ) / 8.0
    gy = (
        (pad[2:, :-2] + 2.0 * pad[2:, 1:-1] + pad[2:, 2:])
        - (pad[:-2, :-2] + 2.0 * pad[:-2, 1:-1] + pad[:-2, 2:])
    ) / 8.0
    gmag = np.sqrt(gx * gx + gy * gy)
    mean_g = float(np.mean(gmag))
    high_edge_frac = float(np.mean(gmag >= 14.0))
    clutter_score = round(max(0.0, min(100.0, mean_g * 3.1 + high_edge_frac * 65.0)), 1)
    negative_space_pct = round(float(np.mean(gmag < 4.5)) * 100.0, 1)
    mh, mw = sh // 2, sw // 2
    quadrant_clutter = {
        "TL": round(float(np.mean(gmag[:mh, :mw])), 1),
        "TR": round(float(np.mean(gmag[:mh, mw:])), 1),
        "BL": round(float(np.mean(gmag[mh:, :mw])), 1),
        "BR": round(float(np.mean(gmag[mh:, mw:])), 1),
    }

    # 3. Exposure / Contrast Dynamic Range & Dark Void Telemetry
    luma_mean = round(float(np.mean(luma)), 1)
    luma_std = round(float(np.std(luma)), 1)
    dynamic_range_pct = round(float(np.percentile(luma, 95) - np.percentile(luma, 5)) / 255.0 * 100.0, 1)
    dark_void_pct = round(float(np.mean(luma < 18.0)) * 100.0, 1)

    # 4. Visual Bible Palette Cohesion (Redmean RGB distance)
    palette = extract_palette_hexes(design_tokens)
    palette_cohesion_score: float | None = None
    if palette:
        # Include universal neutral shadow/highlight tolerances so lighting stays natural
        refs = palette + [(12, 15, 22), (242, 244, 248)]
        flat_rgb = small.reshape(-1, 3)
        if flat_rgb.shape[0] > 900:
            flat_rgb = flat_rgb[:: max(1, flat_rgb.shape[0] // 900)]
        dists = []
        for p in flat_rgb:
            tup = (int(p[0]), int(p[1]), int(p[2]))
            dists.append(min(redmean_rgb_distance(tup, ref) for ref in refs))
        mean_dist = float(np.mean(dists))
        palette_cohesion_score = round(max(0.0, min(100.0, 100.0 * (1.0 - mean_dist / 220.0))), 1)

    dom_hexes = _extract_dominant_hexes(np.asarray(small, dtype=np.uint8), k=3)
    flags: list[str] = []
    if squint_focus_score < 36.0:
        flags.append("scattered_focus")
    if clutter_score > 72.0 and negative_space_pct < 18.0:
        flags.append("high_clutter")
    if palette_cohesion_score is not None and palette_cohesion_score < 48.0:
        flags.append("palette_drift")
    if luma_std < 16.0:
        flags.append("flat_contrast")
    if dark_void_pct > 72.0:
        flags.append("dark_void")

    res: dict[str, Any] = {
        "squint_focus_score": squint_focus_score,
        "focal_xy_norm": [round(fx, 3), round(fy, 3)],
        "focal_cell": focal_cell,
        "clutter_score": clutter_score,
        "negative_space_pct": negative_space_pct,
        "dark_void_pct": dark_void_pct,
        "quadrant_clutter": quadrant_clutter,
        "luma_mean": luma_mean,
        "luma_std": luma_std,
        "dynamic_range_pct": dynamic_range_pct,
        "palette_cohesion_score": palette_cohesion_score,
        "dominant_hexes": dom_hexes,
        "safe_zone": safe_zone,
        "flags": flags,
    }
    if return_saliency:
        res["_saliency_map"] = sal
    return res


def analyze_frames_batch(
    frame_paths: list[Path],
    labels: list[str],
    design_tokens: dict[str, Any] | None = None,
    safe_zone: str = "universal_9x16",
    grid_size: str = "4x4",
    return_maps: bool = False,
) -> dict[str, Any]:
    """Analyze a sequence of frames and summarize cohesion, clutter, focus, and eye-trace jumps."""
    frames: list[dict[str, Any]] = []
    eye_path: list[str] = []
    eye_jumps: list[dict[str, Any]] = []
    flagged: list[str] = []

    for fpath, lbl in zip(frame_paths, labels, strict=False):
        m = analyze_frame_xray(
            fpath,
            design_tokens=design_tokens,
            safe_zone=safe_zone,
            grid_size=grid_size,
            return_saliency=return_maps,
        )
        if m.get("skipped"):
            return {"skipped": True, "reason": m.get("reason", "analysis skipped")}
        m["label"] = lbl
        frames.append(m)
        eye_path.append(str(m["focal_cell"]))
        if m["flags"]:
            flagged.append(lbl)

    for i in range(1, len(eye_path)):
        dist = grid_cell_distance(eye_path[i - 1], eye_path[i], grid_size=grid_size)
        if dist is not None and dist >= 3.0:
            eye_jumps.append(
                {
                    "from": labels[i - 1],
                    "to": labels[i],
                    "from_cell": eye_path[i - 1],
                    "to_cell": eye_path[i],
                    "distance": dist,
                }
            )

    if not frames:
        return {"skipped": True, "reason": "no frames"}

    avg_focus = round(sum(float(f["squint_focus_score"]) for f in frames) / len(frames), 1)
    avg_clutter = round(sum(float(f["clutter_score"]) for f in frames) / len(frames), 1)
    avg_neg = round(sum(float(f["negative_space_pct"]) for f in frames) / len(frames), 1)
    avg_dark_void = round(sum(float(f.get("dark_void_pct", 0.0)) for f in frames) / len(frames), 1)
    coh_vals = [float(f["palette_cohesion_score"]) for f in frames if f["palette_cohesion_score"] is not None]
    if coh_vals:
        avg_cohesion = round(sum(coh_vals) / len(coh_vals), 1)
    else:
        # Cross-frame luminance/dominant color consistency fallback when design_tokens has no hex palette
        lumas = [float(f["luma_mean"]) for f in frames]
        luma_spread = max(lumas) - min(lumas)
        avg_cohesion = round(max(0.0, min(100.0, 100.0 - luma_spread * 0.45)), 1)

    compact_frames = [
        {k: v for k, v in f.items() if k != "_saliency_map"}
        for f in frames
    ]
    out: dict[str, Any] = {
        "skipped": False,
        "summary": {
            "frame_count": len(frames),
            "avg_squint_focus": avg_focus,
            "avg_clutter": avg_clutter,
            "avg_negative_space_pct": avg_neg,
            "avg_dark_void_pct": avg_dark_void,
            "avg_palette_cohesion": avg_cohesion,
            "eye_trace_path": eye_path,
            "eye_trace_jumps": len(eye_jumps),
            "flagged_frames": flagged,
        },
        "eye_trace_jumps_detail": eye_jumps[:6],
        "frames": compact_frames,
    }
    if return_maps:
        out["_maps"] = [f.get("_saliency_map") for f in frames]
    return out


def _inferno_colormap(norm_01: Any) -> Any:
    """Compact pure-NumPy inferno-like RGB LUT (0..1 -> uint8 HxWx3)."""
    import numpy as np

    stops_x = np.array([0.0, 0.25, 0.55, 0.80, 1.0], dtype=np.float32)
    stops_r = np.array([10.0, 88.0, 188.0, 249.0, 252.0], dtype=np.float32)
    stops_g = np.array([8.0, 20.0, 56.0, 146.0, 250.0], dtype=np.float32)
    stops_b = np.array([34.0, 110.0, 84.0, 24.0, 164.0], dtype=np.float32)
    x = np.clip(norm_01, 0.0, 1.0)
    r = np.interp(x, stops_x, stops_r)
    g = np.interp(x, stops_x, stops_g)
    b = np.interp(x, stops_x, stops_b)
    return np.stack([r, g, b], axis=-1).astype(np.uint8)


def _compress_pil_jpeg(img: Any, max_bytes: int = 420_000) -> tuple[bytes, str]:
    for q in (82, 70, 58, 46, 36):
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=q, optimize=True)
        raw = buf.getvalue()
        if len(raw) <= max_bytes:
            return raw, base64.b64encode(raw).decode("ascii")
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=30, optimize=True)
    raw = buf.getvalue()
    return raw, base64.b64encode(raw).decode("ascii")


def render_xray_overlay_strip(
    frame_paths: list[Path],
    labels: list[str],
    batch_res: dict[str, Any],
    out_jpg: Path,
) -> tuple[Path, str]:
    """Render Director's X-Ray Monitor heatmap board (blurred squint view + saliency + focal crosshair + telemetry)."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    frames_meta = batch_res.get("frames") or []
    maps = batch_res.get("_maps") or []
    tiles = []
    max_w = 340 if len(frame_paths) >= 3 else 420

    for idx, (fpath, lbl) in enumerate(zip(frame_paths, labels, strict=False)):
        im = Image.open(fpath).convert("RGB")
        tw, th = im.size
        if tw > max_w:
            scale = max_w / float(tw)
            im = im.resize((max_w, max(120, int(th * scale))), Image.Resampling.BILINEAR)
            tw, th = im.size
        squint = im.filter(ImageFilter.GaussianBlur(radius=3.2))
        sq_arr = np.asarray(squint, dtype=np.float32)

        sal_map = maps[idx] if idx < len(maps) else None
        if sal_map is not None:
            sal_img = Image.fromarray(np.clip(sal_map * 255.0, 0, 255).astype(np.uint8)).resize(
                (tw, th), Image.Resampling.BILINEAR
            )
            sal_norm = np.asarray(sal_img, dtype=np.float32) / 255.0
            heat = _inferno_colormap(sal_norm).astype(np.float32)
            blended = np.clip(sq_arr * 0.48 + heat * 0.52, 0, 255).astype(np.uint8)
            tile = Image.fromarray(blended)
        else:
            tile = squint

        meta = frames_meta[idx] if idx < len(frames_meta) else {}
        fx, fy = meta.get("focal_xy_norm", [0.5, 0.5])
        cx, cy = int(round(fx * (tw - 1))), int(round(fy * (th - 1)))
        draw = ImageDraw.Draw(tile)
        r = 14
        cyan = (34, 211, 238)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=cyan, width=2)
        draw.line([(cx - r - 6, cy), (cx + r + 6, cy)], fill=cyan, width=2)
        draw.line([(cx, cy - r - 6), (cx, cy + r + 6)], fill=cyan, width=2)
        draw.rectangle([0, th - 30, tw, th], fill=(8, 12, 22))
        foc = meta.get("squint_focus_score", "?")
        clut = meta.get("clutter_score", "?")
        cell = meta.get("focal_cell", "?")
        bar_txt = f"{lbl[:12]} | F:{foc} C:{clut} @{cell}"
        draw.text((8, th - 21), bar_txt, fill=(248, 250, 252))
        if meta.get("flags"):
            flag_str = ",".join(meta["flags"][:2])
            pw = min(tw - 12, max(64, len(flag_str) * 7 + 12))
            draw.rectangle([6, 6, 6 + pw, 24], fill=(153, 27, 27))
            draw.text((10, 9), flag_str[:22], fill=(254, 242, 242))
        tiles.append(tile)

    n = len(tiles)
    cols = min(n, 2 if n <= 2 else (3 if n <= 6 else 4))
    rows = (n + cols - 1) // cols
    gap = 8
    cell_w = max(t.width for t in tiles)
    cell_h = max(t.height for t in tiles)
    board = Image.new("RGB", (cols * cell_w + (cols + 1) * gap, rows * cell_h + (rows + 1) * gap), (6, 9, 16))
    for i, t in enumerate(tiles):
        r_i, c_i = divmod(i, cols)
        x = gap + c_i * (cell_w + gap) + (cell_w - t.width) // 2
        y = gap + r_i * (cell_h + gap) + (cell_h - t.height) // 2
        board.paste(t, (x, y))

    raw, b64 = _compress_pil_jpeg(board)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw)
    return out_jpg, b64


def _collect_audio_onsets(beats_json: Path | None, words_json: Path | None) -> list[float]:
    onsets: list[float] = []
    if beats_json and beats_json.exists():
        try:
            bdata = json.loads(beats_json.read_text(encoding="utf-8"))
            for key in ("beats", "drops"):
                vals = bdata.get(key) or []
                for v in vals:
                    if isinstance(v, (int, float)):
                        onsets.append(float(v))
                    elif isinstance(v, dict) and isinstance(v.get("time_s"), (int, float)):
                        onsets.append(float(v["time_s"]))
        except Exception:
            pass
    if words_json and words_json.exists():
        try:
            wdata = json.loads(words_json.read_text(encoding="utf-8"))
            words = wdata.get("words") or []
            prev_end = -10.0
            for w in words:
                st = float(w.get("start", 0.0) or 0.0)
                if st - prev_end >= 0.25:
                    onsets.append(st)
                prev_end = max(prev_end, float(w.get("end", st) or st))
        except Exception:
            pass
    onsets.sort()
    dedup: list[float] = []
    for t in onsets:
        if not dedup or t - dedup[-1] >= 0.08:
            dedup.append(round(t, 3))
    return dedup


def analyze_video_motion_and_av_sync(
    video_path: Path,
    beats_json: Path | None = None,
    words_json: Path | None = None,
) -> dict[str, Any]:
    """Measure VBench-style motion smoothness/jitter, dynamic degree, and AV-onset sync lag (OpenCV + NumPy)."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"skipped": True, "reason": "opencv/numpy not installed"}

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"skipped": True, "reason": "cannot open video"}

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    step = max(1, int(round(fps / 4.0)))  # ~4 FPS sampling
    dt = step / max(1.0, fps)
    prev_gray = None
    mags: list[float] = []
    diffs: list[float] = []
    times: list[float] = []
    idx = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        if idx % step == 0:
            h, w = frame.shape[:2]
            nw = 160
            nh = max(2, int(round(h * nw / max(1, w))))
            gray = cv2.cvtColor(cv2.resize(frame, (nw, nh)), cv2.COLOR_BGR2GRAY)
            if prev_gray is not None:
                diff = float(np.mean(np.abs(gray.astype(np.float32) - prev_gray.astype(np.float32))))
                flow = cv2.calcOpticalFlowFarneback(prev_gray, gray, None, 0.5, 2, 11, 2, 5, 1.1, 0)
                mag = float(np.mean(np.sqrt(flow[..., 0] ** 2 + flow[..., 1] ** 2)))
                mags.append(mag)
                diffs.append(diff)
                times.append(idx / max(1.0, fps))
            prev_gray = gray
        idx += 1
    cap.release()

    if len(mags) < 4:
        return {"skipped": True, "reason": "video too short"}

    m_arr = np.asarray(mags, dtype=np.float32)
    d_arr = np.asarray(diffs, dtype=np.float32)
    cut_thresh = max(26.0, float(np.percentile(d_arr, 95)) * 1.4)
    is_cut = d_arr >= cut_thresh

    # Smoothness & jitter from normalized 2nd derivative on non-cut consecutive intervals
    jitter_vals: list[float] = []
    jitter_spikes = 0
    spike_timestamps_s: list[float] = []
    for i in range(1, len(m_arr) - 1):
        if is_cut[i - 1] or is_cut[i] or is_cut[i + 1]:
            continue
        acc = abs(float(m_arr[i + 1] - 2.0 * m_arr[i] + m_arr[i - 1]))
        jitter_vals.append(acc)
        if acc >= 1.35:
            jitter_spikes += 1
            if i < len(times):
                spike_timestamps_s.append(round(float(times[i]), 2))
    mean_jitter = float(np.mean(jitter_vals)) if jitter_vals else 0.0
    motion_smoothness_score = round(max(0.0, min(100.0, 100.0 * math.exp(-mean_jitter * 0.9))), 1)

    meaningful = np.logical_and(m_arr >= 0.12, m_arr <= 12.0)
    dynamic_degree_score = round(float(np.mean(meaningful)) * 100.0, 1)

    # Visual onsets: cuts + strong flow peaks separated by >= 0.5s
    vis_onsets: list[float] = []
    peak_thresh = max(0.85, float(np.percentile(m_arr, 82)))
    for i in range(len(m_arr)):
        t_s = float(times[i])
        is_peak = (
            i > 0
            and i < len(m_arr) - 1
            and m_arr[i] >= peak_thresh
            and m_arr[i] >= m_arr[i - 1]
            and m_arr[i] >= m_arr[i + 1]
        )
        if bool(is_cut[i]) or is_peak:
            if not vis_onsets or (t_s - vis_onsets[-1]) >= 0.5:
                vis_onsets.append(round(t_s, 3))

    audio_onsets = _collect_audio_onsets(beats_json, words_json)
    av_sync_median_lag_ms: float | None = None
    av_sync_aligned_pct: float | None = None
    if vis_onsets and audio_onsets:
        lags_ms = [min(abs(vo - ao) for ao in audio_onsets) * 1000.0 for vo in vis_onsets]
        av_sync_median_lag_ms = round(float(np.median(lags_ms)), 1)
        aligned = sum(1 for lag in lags_ms if lag <= 180.0)
        av_sync_aligned_pct = round((aligned / len(lags_ms)) * 100.0, 1)

    return {
        "skipped": False,
        "sample_dt_s": round(dt, 3),
        "samples": len(mags),
        "motion_smoothness_score": motion_smoothness_score,
        "jitter_spikes": jitter_spikes,
        "spike_timestamps_s": spike_timestamps_s[:16],
        "dynamic_degree_score": dynamic_degree_score,
        "visual_onsets_count": len(vis_onsets),
        "audio_onsets_count": len(audio_onsets),
        "av_sync_median_lag_ms": av_sync_median_lag_ms,
        "av_sync_aligned_pct": av_sync_aligned_pct,
        "visual_onsets_s": vis_onsets[:16],
    }


def _parse_css_rgb(color_str: str) -> tuple[int, int, int] | None:
    """Parse rgb()/rgba()/#rrggbb CSS color string into (r, g, b)."""
    s = str(color_str or "").strip().lower()
    if s.startswith("#") and len(s) in (7, 9):
        try:
            return int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16)
        except ValueError:
            return None
    m = re.match(r"rgba?\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)", s)
    if m:
        return (
            max(0, min(255, int(round(float(m.group(1)))))),
            max(0, min(255, int(round(float(m.group(2)))))),
            max(0, min(255, int(round(float(m.group(3)))))),
        )
    return None


def _rel_luminance_rgb(rgb: tuple[int, int, int]) -> float:
    def _c(v: int) -> float:
        x = max(0.0, min(1.0, v / 255.0))
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * _c(rgb[0]) + 0.7152 * _c(rgb[1]) + 0.0722 * _c(rgb[2])


def _contrast_ratio_from_lumas(l1: float, l2: float) -> float:
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return round((hi + 0.05) / (lo + 0.05), 2)


def evaluate_dom_audit_with_pixels(
    frame_paths: list[Path],
    labels: list[str],
    dom_reports: list[dict[str, Any] | None],
    safe_zone: str = "universal_9x16",
    min_contrast: float = 3.5,
) -> dict[str, Any]:
    """Aggregate Chromium DOM geometry reports and verify pixel-backed WCAG contrast behind visible text."""
    overlaps: list[dict[str, Any]] = []
    overflows: list[dict[str, Any]] = []
    caption_hits: list[dict[str, Any]] = []
    broken_media: list[dict[str, Any]] = []
    low_contrast: list[dict[str, Any]] = []
    frames_checked = 0

    try:
        from PIL import Image
    except ImportError:
        Image = None  # type: ignore[assignment]

    for fpath, label, report in zip(frame_paths, labels, dom_reports, strict=False):
        if not isinstance(report, dict):
            continue
        frames_checked += 1
        for ov in (report.get("overlaps") or [])[:4]:
            if len(overlaps) < 8:
                overlaps.append({"frame": label, **ov})
        for of in (report.get("safe_zone_overflows") or [])[:4]:
            if len(overflows) < 8:
                overflows.append({"frame": label, **of})
        for cc in (report.get("caption_zone_collisions") or [])[:4]:
            if len(caption_hits) < 8:
                caption_hits.append({"frame": label, **cc})
        for bm in (report.get("broken_media") or [])[:4]:
            if len(broken_media) < 8:
                broken_media.append({"frame": label, **bm})

        text_boxes = report.get("text_boxes") or []
        if Image is None or not text_boxes or not fpath.exists():
            continue
        comp_w = max(1.0, float(report.get("comp_width") or 1080.0))
        comp_h = max(1.0, float(report.get("comp_height") or 1920.0))
        try:
            with Image.open(fpath) as im:
                rgb_im = im.convert("RGB")
                iw, ih = rgb_im.size
                sx, sy = iw / comp_w, ih / comp_h
                pixels = rgb_im.load()
                for tb in text_boxes[:20]:
                    if not isinstance(tb, dict) or len(low_contrast) >= 8:
                        continue
                    fg_rgb = _parse_css_rgb(str(tb.get("color") or ""))
                    if fg_rgb is None:
                        continue
                    x0 = max(0, min(iw - 1, int(float(tb.get("x", 0)) * sx)))
                    y0 = max(0, min(ih - 1, int(float(tb.get("y", 0)) * sy)))
                    x1 = max(x0 + 1, min(iw, int((float(tb.get("x", 0)) + float(tb.get("w", 0))) * sx)))
                    y1 = max(y0 + 1, min(ih, int((float(tb.get("y", 0)) + float(tb.get("h", 0))) * sy)))
                    # Sample narrow border ring outside/around the text box to estimate true background luminance.
                    ring_lumas: list[float] = []
                    pad = max(2, int(round(4 * sx)))
                    rx0, rx1 = max(0, x0 - pad), min(iw - 1, x1 + pad)
                    ry0, ry1 = max(0, y0 - pad), min(ih - 1, y1 + pad)
                    step_x = max(1, (rx1 - rx0) // 8)
                    step_y = max(1, (ry1 - ry0) // 4)
                    for xx in range(rx0, rx1 + 1, step_x):
                        ring_lumas.append(_rel_luminance_rgb(pixels[xx, ry0]))
                        ring_lumas.append(_rel_luminance_rgb(pixels[xx, ry1]))
                    for yy in range(ry0, ry1 + 1, step_y):
                        ring_lumas.append(_rel_luminance_rgb(pixels[rx0, yy]))
                        ring_lumas.append(_rel_luminance_rgb(pixels[rx1, yy]))
                    if not ring_lumas:
                        continue
                    ring_lumas.sort()
                    bg_luma = ring_lumas[len(ring_lumas) // 2]
                    fg_luma = _rel_luminance_rgb(fg_rgb)
                    ratio = _contrast_ratio_from_lumas(fg_luma, bg_luma)
                    if ratio < min_contrast:
                        low_contrast.append(
                            {
                                "frame": label,
                                "text": str(tb.get("text") or "")[:28],
                                "contrast_ratio": ratio,
                            }
                        )
        except Exception:
            continue

    issues: list[str] = []
    if overlaps:
        issues.append(f"{len(overlaps)} text overlap(s) detected")
    if overflows:
        issues.append(f"{len(overflows)} safe-zone overflow(s) ({safe_zone})")
    if caption_hits:
        issues.append(f"{len(caption_hits)} caption-band collision(s)")
    if broken_media:
        issues.append(f"{len(broken_media)} broken media element(s)")
    if low_contrast:
        issues.append(f"{len(low_contrast)} low-contrast text box(es) (< {min_contrast})")

    return {
        "ok": len(issues) == 0,
        "frames_checked": frames_checked,
        "overlap_count": len(overlaps),
        "overflow_count": len(overflows),
        "caption_collision_count": len(caption_hits),
        "broken_media_count": len(broken_media),
        "low_contrast_count": len(low_contrast),
        "overlaps": overlaps,
        "safe_zone_overflows": overflows,
        "caption_zone_collisions": caption_hits,
        "broken_media": broken_media,
        "low_contrast_texts": low_contrast,
        "issues": issues,
    }
