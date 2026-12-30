"""Vision-Grounded Asset Passport (v11.0): Torch-free image/video/SVG/3D inspection -> assets/manifest.json + scenes_src/_assets.ts."""

from __future__ import annotations

import json
import re
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def slugify_asset_key(filename: str) -> str:
    """Convert filename stem into a clean valid TypeScript identifier."""
    stem = Path(str(filename or "asset")).stem
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", stem).strip("_")
    cleaned = re.sub(r"_+", "_", cleaned)
    if not cleaned:
        cleaned = "asset"
    if cleaned[0].isdigit():
        cleaned = f"a_{cleaned}"
    return cleaned


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{max(0, min(255, int(rgb[0]))):02x}{max(0, min(255, int(rgb[1]))):02x}{max(0, min(255, int(rgb[2]))):02x}"


def _extract_dominant_colors_pil(im: Any, k: int = 4) -> list[str]:
    """Fast Pillow palette quantization returning up to k diverse hex colors."""
    try:
        from PIL import Image

        small = im.convert("RGB")
        small.thumbnail((96, 96), Image.Resampling.BILINEAR)
        q = small.quantize(colors=max(k + 2, 6))
        pal = q.getpalette() or []
        counts = sorted(q.getcolors() or [], key=lambda x: x[0], reverse=True)
        out: list[str] = []
        for _cnt, idx in counts:
            base = idx * 3
            if base + 2 >= len(pal):
                continue
            hx = _rgb_to_hex((pal[base], pal[base + 1], pal[base + 2]))
            if hx not in out:
                out.append(hx)
            if len(out) >= k:
                break
        return out
    except Exception:
        return []


def _zone_luma_and_text_from_rgb(rgb_im: Any, subject_bbox: list[float]) -> tuple[dict[str, float], dict[str, str], str]:
    """Compute Rec.709 luminance for top/middle/bottom/left/right zones and optimal text zone."""
    from PIL import Image

    small = rgb_im.convert("RGB")
    small.thumbnail((160, 160), Image.Resampling.BILINEAR)
    w, h = small.size
    pixels = small.load()

    def _stats(x0f: float, y0f: float, x1f: float, y1f: float) -> tuple[float, float]:
        x0 = max(0, min(w - 1, int(x0f * w)))
        x1 = max(x0 + 1, min(w, int(x1f * w)))
        y0 = max(0, min(h - 1, int(y0f * h)))
        y1 = max(y0 + 1, min(h, int(y1f * h)))
        vals: list[float] = []
        for yy in range(y0, y1):
            for xx in range(x0, x1):
                r, g, b = pixels[xx, yy]
                vals.append(0.2126 * r + 0.7152 * g + 0.0722 * b)
        if not vals:
            return 0.0, 0.0
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        return round(mean, 1), round(var ** 0.5, 1)

    zones_spec = {
        "top": (0.0, 0.0, 1.0, 0.30),
        "middle": (0.0, 0.30, 1.0, 0.70),
        "bottom": (0.0, 0.70, 1.0, 1.0),
        "left": (0.0, 0.0, 0.35, 1.0),
        "right": (0.65, 0.0, 1.0, 1.0),
    }
    zone_luma: dict[str, float] = {}
    zone_std: dict[str, float] = {}
    zone_text_color: dict[str, str] = {}
    for zname, coords in zones_spec.items():
        m, s = _stats(*coords)
        zone_luma[zname] = m
        zone_std[zname] = s
        zone_text_color[zname] = "#f8fafc" if m < 140.0 else "#0b1020"

    sy0, sy1 = float(subject_bbox[1]), float(subject_bbox[3])
    cand_zones = (("top", 0.0, 0.30, 0.0), ("bottom", 0.70, 1.0, 0.01), ("middle", 0.30, 0.70, 0.05))
    best_zone = "top"
    best_score = 1e9
    for zname, zy0, zy1, tie_bias in cand_zones:
        overlap = max(0.0, min(sy1, zy1) - max(sy0, zy0)) / max(1e-4, zy1 - zy0)
        score = overlap * 2.0 + (zone_std[zname] / 128.0) * 0.4 + tie_bias
        if score < best_score:
            best_score = score
            best_zone = zname
    return zone_luma, zone_text_color, best_zone


def _compute_subject_bbox(im: Any, has_alpha_cutout: bool) -> list[float]:
    """Normalized [x0, y0, x1, y1] tight alpha bbox (cutouts) or salient region bbox."""
    w, h = im.size
    if w <= 0 or h <= 0:
        return [0.25, 0.25, 0.75, 0.75]

    if has_alpha_cutout:
        alpha = im.convert("RGBA").getchannel("A")
        mask = alpha.point(lambda a: 255 if a > 20 else 0)
        bb = mask.getbbox()
        if bb is not None:
            return [
                round(bb[0] / w, 3),
                round(bb[1] / h, 3),
                round(bb[2] / w, 3),
                round(bb[3] / h, 3),
            ]

    try:
        import numpy as np
        from PIL import Image

        from modal_studio.engines import director_xray

        small = im.convert("RGB")
        small.thumbnail((160, 160), Image.Resampling.BILINEAR)
        arr = np.asarray(small, dtype=np.float32)
        sal = director_xray._compute_saliency_map(arr)
        thresh = float(np.percentile(sal, 80))
        ys, xs = np.where(sal >= max(thresh, 0.25))
        if xs.size >= 8:
            sh, sw = sal.shape
            return [
                round(float(xs.min()) / sw, 3),
                round(float(ys.min()) / sh, 3),
                round(float(xs.max() + 1) / sw, 3),
                round(float(ys.max() + 1) / sh, 3),
            ]
    except Exception:
        pass

    return [0.2, 0.2, 0.8, 0.8]


def _target_canvas_for_aspect(target_aspect: str | None) -> tuple[float, float]:
    norm = str(target_aspect or "").strip().lower()
    if norm in ("21:9", "21x9", "cinema_21x9", "ultrawide"):
        return 2560.0, 1080.0
    if norm in ("16:9", "youtube_1080p", "youtube_4k", "broadcast_ebu", "youtube_16x9", "landscape"):
        return 1920.0, 1080.0
    if norm in ("1:1", "square_1x1", "square"):
        return 1080.0, 1080.0
    if norm in ("4:5", "portrait_4x5"):
        return 1080.0, 1350.0
    return 1080.0, 1920.0


def _detect_project_target_aspect(project_dir: Path | None) -> str | None:
    if project_dir is None:
        return None
    sb_file = project_dir / "storyboard.json"
    if not sb_file.exists():
        return None
    try:
        sb = json.loads(sb_file.read_text(encoding="utf-8"))
        if not isinstance(sb, dict):
            return None
        if sb.get("aspect"):
            return str(sb["aspect"])
        if sb.get("delivery_profile"):
            return str(sb["delivery_profile"])
        w = int(sb.get("width") or 0)
        h = int(sb.get("height") or 0)
        if w > 0 and h > 0:
            r = w / float(h)
            if r >= 2.1:
                return "21:9"
            if r >= 1.5:
                return "16:9"
            if 0.9 <= r <= 1.1:
                return "1:1"
            if 0.72 <= r < 0.9:
                return "4:5"
            return "9:16"
    except Exception:
        return None
    return None


def analyze_image_passport(img_path: Path, target_aspect: str | None = None) -> dict[str, Any]:
    """Extract dimensions, alpha/saliency subject_bbox, zone luminance, best_text_zone, and dominant colors."""
    try:
        from PIL import Image
    except ImportError:
        return {"skipped": True, "reason": "pillow not installed"}

    if not img_path.exists():
        return {}
    try:
        with Image.open(img_path) as raw:
            w, h = raw.size
            has_alpha = raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info)
            is_cutout = False
            if has_alpha:
                rgba = raw.convert("RGBA")
                alpha_small = rgba.getchannel("A").copy()
                alpha_small.thumbnail((128, 128))
                adata = list(alpha_small.getdata())
                if adata:
                    trans_ratio = sum(1 for a in adata if a < 240) / float(len(adata))
                    is_cutout = trans_ratio >= 0.05
                subject_bbox = _compute_subject_bbox(rgba, is_cutout)
                rgb_im = rgba.convert("RGB")
            else:
                rgb_im = raw.convert("RGB")
                subject_bbox = _compute_subject_bbox(rgb_im, False)

            zone_luma, zone_text_color, best_text_zone = _zone_luma_and_text_from_rgb(rgb_im, subject_bbox)
            dominant = _extract_dominant_colors_pil(rgb_im, k=4)
            min_dim = int(min(w, h))
            portrait_upscale_ratio = round(max(1080.0 / float(max(1, w)), 1920.0 / float(max(1, h))), 2)
            tw, th = _target_canvas_for_aspect(target_aspect)
            target_upscale_ratio = round(max(tw / float(max(1, w)), th / float(max(1, h))), 2)
            low_res_warning = bool(min_dim < 720 or target_upscale_ratio > 2.2)
            return {
                "width": int(w),
                "height": int(h),
                "min_dim": min_dim,
                "portrait_upscale_ratio": portrait_upscale_ratio,
                "target_upscale_ratio": target_upscale_ratio,
                "low_res_warning": low_res_warning,
                "aspect_ratio": round(w / float(max(1, h)), 4),
                "has_alpha": bool(has_alpha),
                "is_cutout": bool(is_cutout),
                "subject_bbox": subject_bbox,
                "zone_luminance": zone_luma,
                "zone_text_color": zone_text_color,
                "best_text_zone": best_text_zone,
                "recommended_text_color": zone_text_color.get(best_text_zone, "#f8fafc"),
                "dominant_colors": dominant,
            }
    except Exception as exc:
        return {"error": str(exc)[:160]}


def analyze_model3d_passport(model_path: Path) -> dict[str, Any]:
    """Pure-Python glTF 2.0 (.glb/.gltf) parser extracting mesh names and overall bounding box."""
    if not model_path.exists():
        return {}
    try:
        gltf: dict[str, Any]
        suf = model_path.suffix.lower()
        if suf == ".glb":
            raw = model_path.read_bytes()
            if len(raw) < 20 or raw[:4] != b"glTF":
                return {}
            _magic, _version, _length = struct.unpack_from("<4sII", raw, 0)
            chunk_len, chunk_type = struct.unpack_from("<II", raw, 12)
            if chunk_type != 0x4E4F534A or 20 + chunk_len > len(raw):
                return {}
            gltf = json.loads(raw[20 : 20 + chunk_len].decode("utf-8", errors="replace"))
        elif suf == ".gltf":
            gltf = json.loads(model_path.read_text(encoding="utf-8", errors="replace"))
        else:
            return {}

        meshes = gltf.get("meshes") or []
        accessors = gltf.get("accessors") or []
        materials = gltf.get("materials") or []
        textures = gltf.get("textures") or []
        images = gltf.get("images") or []
        has_textures = bool(textures or images)
        mesh_names = [str(m.get("name")) for m in meshes if isinstance(m, dict) and m.get("name")][:16]
        mins: list[list[float]] = []
        maxs: list[list[float]] = []
        for mesh in meshes:
            if not isinstance(mesh, dict):
                continue
            for prim in mesh.get("primitives") or []:
                attrs = prim.get("attributes") if isinstance(prim, dict) else None
                pos_idx = attrs.get("POSITION") if isinstance(attrs, dict) else None
                if isinstance(pos_idx, int) and 0 <= pos_idx < len(accessors):
                    acc = accessors[pos_idx]
                    mn, mx = acc.get("min"), acc.get("max")
                    if isinstance(mn, list) and len(mn) == 3 and isinstance(mx, list) and len(mx) == 3:
                        mins.append([float(v) for v in mn])
                        maxs.append([float(v) for v in mx])
        out: dict[str, Any] = {
            "format": suf.lstrip("."),
            "mesh_count": len(meshes),
            "mesh_names": mesh_names,
            "material_count": len(materials),
            "texture_count": len(textures) or len(images),
            "has_textures": has_textures,
            "untextured_clay_warning": not has_textures,
            "recommended_target_size": 2.6,
        }
        if mins and maxs:
            bmin = [round(min(v[i] for v in mins), 4) for i in range(3)]
            bmax = [round(max(v[i] for v in maxs), 4) for i in range(3)]
            dims = [round(max(0.0, bmax[i] - bmin[i]), 4) for i in range(3)]
            out["bbox_min"] = bmin
            out["bbox_max"] = bmax
            out["dimensions_xyz"] = dims
            out["max_extent"] = round(max(dims), 4)
        return out
    except Exception as exc:
        return {"error": str(exc)[:160]}


def analyze_video_passport(vid_path: Path, video_probe: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build video passport from ffprobe metadata + optional fast first-frame color/luminance + shot cuts."""
    info: dict[str, Any] = {}
    if isinstance(video_probe, dict):
        for k in ("width", "height", "duration_s", "codec", "has_audio"):
            if video_probe.get(k) is not None:
                info[k] = video_probe[k]
    w = int(info.get("width") or 0)
    h = int(info.get("height") or 0)
    if w > 0 and h > 0:
        min_dim = int(min(w, h))
        portrait_upscale_ratio = round(max(1080.0 / float(w), 1920.0 / float(h)), 2)
        info["min_dim"] = min_dim
        info["portrait_upscale_ratio"] = portrait_upscale_ratio
        info["low_res_warning"] = bool(min_dim < 720)
        info["aspect_ratio"] = round(w / float(h), 4)
    dur = float(info.get("duration_s") or 0.0)

    if vid_path.exists():
        # Optional single-frame visual profile (best-effort, fast)
        try:
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
                tmp_jpg = Path(tf.name)
            try:
                sample_t = min(1.0, max(0.0, dur * 0.25))
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-ss",
                        f"{sample_t:.2f}",
                        "-i",
                        str(vid_path),
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale=320:-2",
                        str(tmp_jpg),
                    ],
                    capture_output=True,
                    timeout=8,
                    check=False,
                )
                if tmp_jpg.exists() and tmp_jpg.stat().st_size > 0:
                    img_p = analyze_image_passport(tmp_jpg)
                    for k in ("dominant_colors", "zone_luminance", "zone_text_color", "best_text_zone", "recommended_text_color", "subject_bbox"):
                        if k in img_p:
                            info[k] = img_p[k]
            finally:
                tmp_jpg.unlink(missing_ok=True)
        except Exception:
            pass

        # Optional fast scene-change probe
        try:
            proc = subprocess.run(
                [
                    "ffmpeg",
                    "-i",
                    str(vid_path),
                    "-filter:v",
                    "select='gt(scene,0.32)',showinfo",
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            pts_list = [round(float(m), 2) for m in re.findall(r"pts_time:(\d+(?:\.\d+)?)", proc.stderr or "")]
            if pts_list:
                info["auto_shots"] = pts_list[:16]
        except Exception:
            pass
    return info


def inspect_asset_passport(
    asset_path: Path,
    project_dir: Path,
    asset_kind: str = "image",
    video_probe: dict[str, Any] | None = None,
    svg_meta: dict[str, Any] | None = None,
    target_aspect: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """Dispatch inspection across image/video/svg/model_3d/audio and attach workspace paths."""
    rel_path = asset_path.relative_to(project_dir).as_posix()
    assets_root = project_dir / "assets"
    try:
        static_path = asset_path.relative_to(assets_root).as_posix()
    except ValueError:
        static_path = rel_path

    suf = asset_path.suffix.lower()
    kind = str(asset_kind or "other").lower()
    entry: dict[str, Any] = {
        "key": slugify_asset_key(asset_path.name),
        "filename": asset_path.name,
        "kind": kind,
        "rel_path": rel_path,
        "static_path": static_path,
        "size_bytes": asset_path.stat().st_size if asset_path.exists() else 0,
    }
    if kind == "image" or suf in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        eff_aspect = target_aspect or _detect_project_target_aspect(project_dir)
        entry.update(analyze_image_passport(asset_path, target_aspect=eff_aspect))
    elif kind == "video" or suf in (".mp4", ".webm", ".mov", ".m4v"):
        entry.update(analyze_video_passport(asset_path, video_probe=video_probe))
    elif kind == "model_3d" or suf in (".glb", ".gltf"):
        entry.update(analyze_model3d_passport(asset_path))
    elif kind == "svg" or suf == ".svg":
        if isinstance(svg_meta, dict):
            entry["svg_meta"] = svg_meta
    clean_note = str(note or "").strip()[:400]
    if clean_note:
        entry["note"] = clean_note
    return entry


def update_asset_manifest_and_ts(project_dir: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Update assets/manifest.json and regenerate strictly typed scenes_src/_assets.ts."""
    assets_dir = project_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = assets_dir / "manifest.json"
    manifest: dict[str, Any] = {"schema_version": "1.0", "assets": {}}
    if manifest_path.exists():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("assets"), dict):
                manifest = loaded
        except Exception:
            pass

    key = str(entry.get("key") or slugify_asset_key(str(entry.get("filename") or "asset")))
    existing = manifest["assets"].get(key)
    if isinstance(existing, dict) and existing.get("rel_path") != entry.get("rel_path"):
        key = slugify_asset_key(str(entry.get("rel_path") or key))
        entry = {**entry, "key": key}
    elif isinstance(existing, dict) and existing.get("note") and not entry.get("note"):
        entry = {**entry, "note": existing["note"]}
    # Compute normalized 0..1 UVs for exact pixel-accurate overlays (focus_uv & subject_uv)
    ew = float(entry.get("width") or 0)
    eh = float(entry.get("height") or 0)
    if ew > 0 and eh > 0:
        sb = entry.get("subject_bbox")
        if isinstance(sb, (list, tuple)) and len(sb) == 4:
            # subject_bbox from _compute_subject_bbox is already normalized [u0, v0, u1, v1]
            svals = [float(x) for x in sb]
            if max(svals) <= 1.05:
                entry = {**entry, "subject_uv": [round(max(0.0, min(1.0, v)), 4) for v in svals]}
            else:
                entry = {
                    **entry,
                    "subject_uv": [
                        round(max(0.0, min(1.0, svals[0] / ew)), 4),
                        round(max(0.0, min(1.0, svals[1] / eh)), 4),
                        round(max(0.0, min(1.0, (svals[0] + svals[2]) / ew)), 4),
                        round(max(0.0, min(1.0, (svals[1] + svals[3]) / eh)), 4),
                    ],
                }
        fb = entry.get("focus_bbox")
        if isinstance(fb, (list, tuple)) and len(fb) == 4:
            fvals = [float(x) for x in fb]
            if max(fvals) <= 1.05:
                entry = {**entry, "focus_uv": [round(max(0.0, min(1.0, v)), 4) for v in fvals]}
            else:
                # capture_webpage focus_bbox is [x, y, w, h] in image pixels
                entry = {
                    **entry,
                    "focus_uv": [
                        round(max(0.0, min(1.0, fvals[0] / ew)), 4),
                        round(max(0.0, min(1.0, fvals[1] / eh)), 4),
                        round(max(0.0, min(1.0, (fvals[0] + fvals[2]) / ew)), 4),
                        round(max(0.0, min(1.0, (fvals[1] + fvals[3]) / eh)), 4),
                    ],
                }
    manifest["assets"][key] = entry
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    all_assets: dict[str, dict[str, Any]] = manifest["assets"]
    entries_ts = ",\n".join(
        f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}"
        for k, v in sorted(all_assets.items())
    )
    ts_src = f"""// Auto-generated by OneAll Studio v11.0 Vision-Grounded Asset Passport. Do not edit manually.
export type AssetZone = "top" | "middle" | "bottom" | "left" | "right";

export interface AssetPassportEntry {{
  readonly key: string;
  readonly filename: string;
  readonly kind: string;
  readonly rel_path: string;
  readonly static_path: string;
  readonly size_bytes: number;
  readonly width?: number;
  readonly height?: number;
  readonly min_dim?: number;
  readonly portrait_upscale_ratio?: number;
  readonly target_upscale_ratio?: number;
  readonly low_res_warning?: boolean;
  readonly aspect_ratio?: number;
  readonly duration_s?: number;
  readonly codec?: string;
  readonly has_audio?: boolean;
  readonly has_alpha?: boolean;
  readonly is_cutout?: boolean;
  readonly subject_bbox?: readonly [number, number, number, number];
  readonly subject_uv?: readonly [number, number, number, number];
  readonly focus_bbox?: readonly [number, number, number, number] | null;
  readonly focus_uv?: readonly [number, number, number, number] | null;
  readonly focus_bboxes?: Record<string, readonly [number, number, number, number]>;
  readonly zone_luminance?: Record<string, number>;
  readonly zone_text_color?: Record<string, string>;
  readonly best_text_zone?: string;
  readonly recommended_text_color?: string;
  readonly dominant_colors?: readonly string[];
  readonly auto_shots?: readonly number[];
  readonly bbox_min?: readonly [number, number, number];
  readonly bbox_max?: readonly [number, number, number];
  readonly dimensions_xyz?: readonly [number, number, number];
  readonly max_extent?: number;
  readonly recommended_target_size?: number;
  readonly format?: string;
  readonly mesh_count?: number;
  readonly mesh_names?: readonly string[];
  readonly material_count?: number;
  readonly texture_count?: number;
  readonly has_textures?: boolean;
  readonly untextured_clay_warning?: boolean;
  readonly svg_meta?: Record<string, unknown>;
  readonly note?: string;
}}

export const ASSETS = {{
{entries_ts}
}} as const satisfies Record<string, AssetPassportEntry>;

export type AssetKey = keyof typeof ASSETS;
export const ASSET_LIST: readonly AssetPassportEntry[] = Object.values(ASSETS);

export function textColorForZone(assetKey: AssetKey, zone: AssetZone = "top"): string {{
  const entry = ASSETS[assetKey] as AssetPassportEntry | undefined;
  return entry?.zone_text_color?.[zone] ?? "#f8fafc";
}}

/**
 * Convert normalized [u0, v0, u1, v1] (focus_uv / subject_uv) to exact CSS pixel coordinates
 * inside a rendered image container of (renderedW x renderedH) shifted by (offsetX, offsetY).
 */
export function mapUvToRect(
  uv: readonly [number, number, number, number] | null | undefined,
  renderedW: number,
  renderedH: number,
  offsetX = 0,
  offsetY = 0,
): {{ left: number; top: number; width: number; height: number }} | null {{
  if (!uv || uv.length !== 4) return null;
  const left = uv[0] * renderedW + offsetX;
  const top = uv[1] * renderedH + offsetY;
  const width = Math.max(0, (uv[2] - uv[0]) * renderedW);
  const height = Math.max(0, (uv[3] - uv[1]) * renderedH);
  return {{ left, top, width, height }};
}}
"""
    scenes_dir = project_dir / "scenes_src"
    scenes_dir.mkdir(parents=True, exist_ok=True)
    assets_ts_path = scenes_dir / "_assets.ts"
    assets_ts_path.write_text(ts_src, encoding="utf-8")
    return {"manifest_file": "assets/manifest.json", "assets_ts_file": "scenes_src/_assets.ts", "key": key, "asset_count": len(all_assets)}
