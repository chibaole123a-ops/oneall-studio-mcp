"""Persistent project workspace, studio knowledge base, _recent_dna.json, and Multi-AI Relay."""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
PROJECT_SUBDIRS = (
    "character_bank",
    "assets",
    "audio",
    "scenes_src",
    "scenes_cache",
    "qc_reports",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_project_id(project_id: str) -> str:
    if not project_id or not PROJECT_ID_RE.match(project_id):
        raise ValueError(
            "project_id must match ^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$ (prefix _test_ allowed? "
            "use alphanumeric/underscore)"
        )
    return project_id


def safe_resolve(base: Path, rel_path: str) -> Path:
    """Resolve rel_path strictly inside base directory, blocking traversal."""
    cleaned = rel_path.replace("\\", "/").lstrip("/")
    if ".." in cleaned.split("/"):
        raise ValueError(f"Path traversal blocked: {rel_path}")
    resolved_base = base.resolve()
    target = (resolved_base / cleaned).resolve()
    if target != resolved_base and resolved_base not in target.parents:
        raise ValueError(f"Path escapes root directory: {rel_path}")
    return target


def read_recent_dna(projects_root: Path, limit: int = 10) -> list[dict[str, Any]]:
    dna_file = projects_root / "_recent_dna.json"
    if not dna_file.exists():
        return []
    try:
        data = json.loads(dna_file.read_text(encoding="utf-8"))
        return data[-limit:] if isinstance(data, list) else []
    except Exception:
        return []


def record_published_dna(projects_root: Path, project_id: str, dna: dict[str, Any]) -> bool:
    """Append published video DNA fingerprint, skipping _test_* projects."""
    if project_id.startswith("_test_"):
        return False
    projects_root.mkdir(parents=True, exist_ok=True)
    entries = read_recent_dna(projects_root, limit=50)
    entries = [e for e in entries if e.get("project_id") != project_id]
    entries.append({"project_id": project_id, "published_at": _utc_now(), **dna})
    entries = entries[-10:]
    (projects_root / "_recent_dna.json").write_text(
        json.dumps(entries, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return True


def build_live_dashboard(project_dir: Path) -> dict[str, Any]:
    """Compute real-time project progress directly from files on disk ($0, always accurate)."""
    script_file = project_dir / "script.md"
    research_file = project_dir / "research.md"
    sb_file = project_dir / "storyboard.json"
    choreo_file = project_dir / "choreography.json"
    assets_dir = project_dir / "assets"
    audio_dir = project_dir / "audio"
    scenes_dir = project_dir / "scenes_src"
    cache_dir = project_dir / "scenes_cache"
    qc_dir = project_dir / "qc_reports"

    asset_files = [
        p.relative_to(assets_dir).as_posix()
        for p in sorted(assets_dir.rglob("*"))
        if p.is_file() and p.name != "manifest.json"
    ] if assets_dir.exists() else []

    word_count = 0
    narration_dur_s = 0.0
    wt_file = audio_dir / "word_timestamps.json"
    if wt_file.exists():
        try:
            wt = json.loads(wt_file.read_text(encoding="utf-8"))
            words = wt.get("words") or []
            word_count = len(words)
            if words:
                narration_dur_s = round(max(float(w.get("end", 0.0) or 0.0) for w in words if isinstance(w, dict)), 2)
        except Exception:
            pass

    bpm = 0.0
    beats_file = audio_dir / "beats.json"
    if beats_file.exists():
        try:
            bpm = round(float(json.loads(beats_file.read_text(encoding="utf-8")).get("bpm") or 0.0), 1)
        except Exception:
            pass

    has_voice = any((audio_dir / fn).exists() for fn in ("voice_enhanced.wav", "voice_raw.wav", "narration.wav"))
    has_master_mix = (audio_dir / "master_mix.wav").exists()

    scene_count = 0
    sb_duration_s = 0.0
    engines: list[str] = []
    if sb_file.exists():
        try:
            sb = json.loads(sb_file.read_text(encoding="utf-8"))
            scenes = [s for s in (sb.get("scenes") or []) if isinstance(s, dict)]
            scene_count = len(scenes)
            sb_duration_s = round(sum(max(0.0, float(s.get("duration_s", 0.0) or 0.0)) for s in scenes), 2)
            engines = sorted({str((s.get("visual") or {}).get("engine") or "remotion") for s in scenes})
        except Exception:
            pass

    tsx_files = sorted(
        p.relative_to(scenes_dir).as_posix()
        for p in scenes_dir.rglob("*.tsx")
        if p.is_file()
    ) if scenes_dir.exists() else []
    rendered_clips = sorted(p.name for p in cache_dir.glob("*.mp4")) if cache_dir.exists() else []

    qc_files = sorted(p.name for p in qc_dir.glob("*.jpg")) if qc_dir.exists() else []
    audit_file = qc_dir / "audit.json"
    audit_passed: bool | None = None
    audit_lufs: float | None = None
    if audit_file.exists():
        try:
            au = json.loads(audit_file.read_text(encoding="utf-8"))
            audit_passed = bool(au.get("passed"))
            audit_lufs = au.get("integrated_lufs")
        except Exception:
            pass

    has_final = (project_dir / "final.mp4").exists()
    has_thumb = (project_dir / "thumbnail.jpg").exists() or (project_dir / "thumbnail_clean.jpg").exists()
    has_storyboard_md = (project_dir / "storyboard.md").exists()
    has_timeline_master_md = (project_dir / "timeline_master.md").exists()

    if has_final and has_thumb and audit_passed is not None:
        stage = "step_5_ready_or_published"
        suggested_next = "qc_and_publish(action='publish') if not published yet, or inspect trace_report."
    elif has_final:
        stage = "step_5_mastered"
        suggested_next = "Call qc_and_publish(action='audit') then action='publish'."
    elif rendered_clips:
        stage = "step_5_rendered"
        suggested_next = "Call assemble_and_master to package final.mp4."
    elif tsx_files or (sb_file.exists() and engines and engines != ["remotion"]):
        stage = "step_4_build_and_review"
        suggested_next = (
            "Edit on timeline, spot/mix audio via mix_master_audio, review with av_review/motion_burst, then render_scenes."
        )
    elif has_timeline_master_md or (scenes_dir / "_cues.ts").exists() or has_voice or bpm > 0:
        stage = "step_3_timeline_ready"
        suggested_next = "Read timeline_master.md and build scenes on the timeline (Step 4)."
    elif has_storyboard_md or script_file.exists():
        stage = "step_2_storyboard"
        suggested_next = "Inspect storyboard_board.jpg + lint_script, finalize script, then lock voice/beats (Step 3)."
    else:
        stage = "step_1_research_and_script"
        suggested_next = "Research facts/media/trends, choose style, write full script & storyboard.md (Steps 1-2)."

    return {
        "stage": stage,
        "suggested_next": suggested_next,
        "storyboard_md": has_storyboard_md,
        "timeline_master_md": has_timeline_master_md,
        "script_md": script_file.exists(),
        "research_md": research_file.exists(),
        "assets_count": len(asset_files),
        "has_assets_ts": (scenes_dir / "_assets.ts").exists(),
        "master_clock": {
            "has_voice": has_voice,
            "word_count": word_count,
            "narration_duration_s": narration_dur_s,
            "bpm": bpm,
            "has_cues_ts": (scenes_dir / "_cues.ts").exists(),
            "has_timeline_master_md": has_timeline_master_md,
            "has_master_mix": has_master_mix,
        },
        "timeline": {
            "has_storyboard": sb_file.exists(),
            "scene_count": scene_count,
            "duration_s": sb_duration_s,
            "engines": engines,
            "has_choreography": choreo_file.exists(),
            "has_timeline_map": (qc_dir / "timeline_map.jpg").exists(),
        },
        "build_and_review": {
            "tsx_count": len(tsx_files),
            "qc_previews": qc_files[:12],
            "rendered_clips": len(rendered_clips),
        },
        "delivery": {
            "has_final_mp4": has_final,
            "has_thumbnail": has_thumb,
            "audit_passed": audit_passed,
            "audit_lufs": audit_lufs,
        },
    }


def build_resume_brief(project_dir: Path, state: dict[str, Any]) -> str:
    files = []
    if project_dir.exists():
        for p in sorted(project_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(project_dir).as_posix()
                files.append(rel)
    dash = build_live_dashboard(project_dir)
    note = state.get("handoff_note", "")
    job_ids = state.get("job_ids", [])[-5:]
    return (
        f"Project `{state.get('project_id', project_dir.name)}` | stage={dash['stage']} | "
        f"files={len(files)} | assets={dash['assets_count']} | scenes={dash['timeline']['scene_count']} | "
        f"recent_jobs={job_ids}" + (f" | handoff={note}" if note else "")
    )


def extract_project_dna(
    project_dir: Path,
    audit: dict[str, Any],
    extra_dna: dict[str, Any] | None = None,
    audit_waiver: str = "",
) -> dict[str, Any]:
    """Extract factual, objective production metadata for _recent_dna.json."""
    dna: dict[str, Any] = {
        "delivery_profile": audit.get("delivery_profile"),
        "resolution": audit.get("resolution"),
        "duration_s": audit.get("duration_s"),
    }
    sb_path = project_dir / "storyboard.json"
    if sb_path.exists():
        try:
            sb = json.loads(sb_path.read_text(encoding="utf-8"))
            scenes = sb.get("scenes") if isinstance(sb, dict) else None
            if isinstance(scenes, list):
                dna["scene_count"] = len(scenes)
                engines = sorted(
                    {
                        str(s["visual"]["engine"])
                        for s in scenes
                        if isinstance(s, dict)
                        and isinstance(s.get("visual"), dict)
                        and s["visual"].get("engine")
                    }
                )
                if engines:
                    dna["engines"] = engines
        except Exception:
            pass
    tokens_path = project_dir / "design_tokens.json"
    if tokens_path.exists():
        try:
            tokens = json.loads(tokens_path.read_text(encoding="utf-8"))
            if isinstance(tokens, dict):
                if tokens.get("palette"):
                    dna["palette"] = tokens["palette"]
                if tokens.get("fonts"):
                    dna["fonts"] = tokens["fonts"]
        except Exception:
            pass
    if extra_dna:
        dna.update(extra_dna)
    if audit_waiver:
        dna["audit_waiver"] = audit_waiver
    return dna


def _normalize_project_id(project_id: str) -> str:
    # Allow _test_* prefix cleanly for automated tests & smoke checks.
    if not project_id or not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_-]{1,63}$", project_id):
        raise ValueError(f"Invalid project_id: {project_id}")
    if ".." in project_id:
        raise ValueError(f"Invalid project_id: {project_id}")
    return project_id


def _render_asset_board(
    pdir: Path,
    raw_spec: str,
    page_hint: int | None = None,
) -> dict[str, Any]:
    """Render a $0 paginated 3x3 (9 tiles/page, ~380px/tile) Director's Asset Board with Smart Bins."""
    import base64
    import io
    import re

    spec = raw_spec.strip().strip("/")
    m = re.match(r"^assets(?::(all|used|unused|low_res))?(?:#(\d+))?$", spec, re.IGNORECASE)
    bin_filter = (m.group(1) or "all").lower() if m else "all"
    page_req = int(m.group(2)) if (m and m.group(2)) else (int(page_hint) if page_hint else 1)
    page_req = max(1, page_req)

    assets_dir = pdir / "assets"
    script_file = pdir / "script.md"
    script_txt = script_file.read_text(encoding="utf-8", errors="replace") if script_file.exists() else ""

    manifest_by_fname: dict[str, dict[str, Any]] = {}
    manifest_file = assets_dir / "manifest.json"
    if manifest_file.exists():
        try:
            raw_m = json.loads(manifest_file.read_text(encoding="utf-8"))
            entries = raw_m.get("assets") if isinstance(raw_m, dict) and isinstance(raw_m.get("assets"), dict) else (raw_m if isinstance(raw_m, dict) else {})
            for _k, v in entries.items():
                if isinstance(v, dict) and v.get("filename"):
                    manifest_by_fname[str(v["filename"])] = v
        except Exception:
            pass

    img_exts = {".jpg", ".jpeg", ".png", ".webp"}
    vid_exts = {".mp4", ".mov", ".webm", ".mkv"}
    aud_exts = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}
    m3d_exts = {".glb", ".gltf"}

    image_entries: list[dict[str, Any]] = []
    videos: list[dict[str, Any]] = []
    models_3d: list[dict[str, Any]] = []
    audios: list[dict[str, Any]] = []
    svgs: list[dict[str, Any]] = []

    if assets_dir.exists():
        candidates: list[Path] = []
        for entry in sorted(assets_dir.iterdir(), key=lambda x: x.name.lower()):
            if entry.is_file() and entry.name != "manifest.json" and not entry.name.startswith("."):
                candidates.append(entry)
            elif entry.is_dir() and entry.name in ("models", "vectors"):
                for sub in sorted(entry.iterdir(), key=lambda x: x.name.lower()):
                    if sub.is_file() and not sub.name.startswith("."):
                        candidates.append(sub)

        for fp in candidates:
            rel_name = fp.relative_to(assets_dir).as_posix()
            fname = fp.name
            ext = fp.suffix.lower()
            meta = manifest_by_fname.get(fname) or manifest_by_fname.get(rel_name) or {}
            in_script = bool(script_txt) and (fname in script_txt or rel_name in script_txt or fp.stem in script_txt)
            low_res = bool(meta.get("low_res_warning"))

            if ext in img_exts:
                image_entries.append({
                    "path": fp,
                    "filename": fname,
                    "rel_path": f"assets/{rel_name}",
                    "width": meta.get("width"),
                    "height": meta.get("height"),
                    "low_res": low_res,
                    "in_script": in_script,
                })
            elif ext in vid_exts:
                videos.append({
                    "filename": fname,
                    "width": meta.get("width"),
                    "height": meta.get("height"),
                    "duration_s": meta.get("duration_s"),
                    "has_audio": meta.get("has_audio"),
                    "low_res": low_res,
                    "in_script": in_script,
                })
            elif ext in m3d_exts:
                models_3d.append({
                    "filename": rel_name,
                    "has_textures": meta.get("has_textures"),
                    "in_script": in_script,
                })
            elif ext in aud_exts:
                audios.append({
                    "filename": fname,
                    "duration_s": meta.get("duration_s"),
                    "size_bytes": fp.stat().st_size,
                    "in_script": in_script,
                })
            elif ext == ".svg":
                svgs.append({"filename": rel_name, "in_script": in_script})

    all_non_img = videos + models_3d + audios + svgs
    used_list = [e["filename"] for e in image_entries if e["in_script"]] + [e["filename"] for e in all_non_img if e["in_script"]]
    unused_list = [e["filename"] for e in image_entries if not e["in_script"]] + [e["filename"] for e in all_non_img if not e["in_script"]]
    low_res_list = [e["filename"] for e in image_entries if e["low_res"]] + [e["filename"] for e in videos if e["low_res"]]

    if bin_filter == "used":
        filtered_imgs = [e for e in image_entries if e["in_script"]]
    elif bin_filter == "unused":
        filtered_imgs = [e for e in image_entries if not e["in_script"]]
    elif bin_filter == "low_res":
        filtered_imgs = [e for e in image_entries if e["low_res"]]
    else:
        filtered_imgs = list(image_entries)

    per_page = 9  # 3x3 optimal VLM legibility (~380px/tile, <= 440 KB)
    total_filtered = len(filtered_imgs)
    total_pages = max(1, (total_filtered + per_page - 1) // per_page)
    page = min(page_req, total_pages)
    page_imgs = filtered_imgs[(page - 1) * per_page : page * per_page]

    bins_data: dict[str, Any] = {
        "filter": bin_filter,
        "page": page,
        "total_pages": total_pages,
        "per_page": per_page,
        "images_total": len(image_entries),
        "images_in_bin": total_filtered,
        "images_on_page": [e["filename"] for e in page_imgs],
        "used_in_script": used_list,
        "unused": unused_list,
        "low_res": low_res_list,
        "videos": videos,
        "models_3d": models_3d,
        "audio": audios,
        "svgs": svgs,
    }

    if not page_imgs:
        return {
            "ok": True,
            "status": "done",
            "summary": (
                f"Asset Board (`assets:{bin_filter}`): 0 images in this bin "
                f"(total assets: {len(image_entries)} images, {len(videos)} videos, "
                f"{len(models_3d)} 3D, {len(audios)} audio, {len(svgs)} svgs)."
            ),
            "next_step_hint": "Ingest images/videos via ingest_asset, or inspect clips via research_and_trends(action='inspect_video').",
            "data": bins_data,
        }

    try:
        from PIL import Image, ImageDraw, ImageFont, ImageOps
    except ImportError:
        return {
            "ok": False,
            "error_code": "PILLOW_MISSING",
            "summary": "Pillow is required for asset_board rendering.",
        }

    font = None
    for fpath in (
        Path("/vol/brain/library/fonts/BeVietnamPro-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ):
        if fpath.exists():
            try:
                font = ImageFont.truetype(str(fpath), 13)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()

    cols = min(3, max(1, len(page_imgs)))
    rows = (len(page_imgs) + cols - 1) // cols
    tile_w, tile_h = 380, 268
    header_h = 28
    gap = 10
    top_banner_h = 34
    cell_h = header_h + tile_h
    sheet_w = cols * tile_w + gap * (cols + 1)
    sheet_h = top_banner_h + rows * cell_h + gap * (rows + 1)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (7, 11, 20))
    sdraw = ImageDraw.Draw(sheet)

    banner_txt = (
        f"Asset Board [{bin_filter.upper()}] | Page {page}/{total_pages} "
        f"| img={len(image_entries)} vid={len(videos)} 3d={len(models_3d)} aud={len(audios)}"
    )
    sdraw.text((gap, 9), banner_txt, fill=(226, 232, 240), font=font)

    for idx, item in enumerate(page_imgs):
        r, c = divmod(idx, cols)
        x0 = gap + c * (tile_w + gap)
        y0 = top_banner_h + gap + r * (cell_h + gap)
        cell = Image.new("RGB", (tile_w, cell_h), (14, 21, 36))
        cdraw = ImageDraw.Draw(cell)
        cdraw.rectangle([0, 0, tile_w, header_h], fill=(20, 30, 48))

        nat_w, nat_h = item.get("width"), item.get("height")
        try:
            with Image.open(item["path"]) as im_raw:
                rgb = im_raw.convert("RGB")
                if not nat_w or not nat_h:
                    nat_w, nat_h = rgb.size
                    if min(nat_w, nat_h) < 720:
                        item["low_res"] = True
                fitted = ImageOps.contain(rgb, (tile_w - 8, tile_h - 8), Image.Resampling.LANCZOS)
                px = (tile_w - fitted.width) // 2
                py = header_h + (tile_h - fitted.height) // 2
                cell.paste(fitted, (px, py))
        except Exception:
            cdraw.text((12, header_h + 120), "Unreadable image", fill=(248, 113, 113), font=font)

        # Status pill badge: LOW RES > IN SCRIPT > UNUSED
        if item["low_res"]:
            badge_txt, badge_bg, badge_fg = "LOW RES", (239, 68, 68), (255, 255, 255)
        elif item["in_script"]:
            badge_txt, badge_bg, badge_fg = "IN SCRIPT", (34, 197, 94), (6, 12, 20)
        else:
            badge_txt, badge_bg, badge_fg = "UNUSED", (245, 158, 11), (10, 14, 22)

        bw = max(68, len(badge_txt) * 8 + 12)
        cdraw.rectangle([tile_w - bw - 4, 4, tile_w - 4, header_h - 4], fill=badge_bg)
        cdraw.text((tile_w - bw + 2, 6), badge_txt, fill=badge_fg, font=font)

        dim_str = f"{nat_w}x{nat_h}" if nat_w and nat_h else ""
        fname_short = item["filename"]
        max_name = max(14, (tile_w - bw - 82) // 7)
        if len(fname_short) > max_name:
            fname_short = fname_short[: max_name - 2] + ".."
        cdraw.text((6, 6), f"{fname_short} {dim_str}".strip(), fill=(241, 245, 249), font=font)
        cdraw.rectangle([0, 0, tile_w - 1, cell_h - 1], outline=(51, 65, 85), width=1)
        sheet.paste(cell, (x0, y0))

    raw_bytes = b""
    for q in (86, 76, 66, 54):
        buf = io.BytesIO()
        sheet.save(buf, format="JPEG", quality=q, optimize=True)
        raw_bytes = buf.getvalue()
        if len(raw_bytes) <= 440_000:
            break

    qc_dir = pdir / "qc_reports"
    qc_dir.mkdir(parents=True, exist_ok=True)
    board_name = "asset_board.jpg" if (bin_filter == "all" and page == 1) else f"asset_board_{bin_filter}_p{page}.jpg"
    (qc_dir / board_name).write_bytes(raw_bytes)
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    bins_data["board_path"] = f"qc_reports/{board_name}"
    bins_data["bytes"] = len(raw_bytes)

    next_hint = (
        f"Call inspect_image_grid(path='assets:{bin_filter}#{page + 1}') for next page, "
        "or inspect_image_grid(path='assets/<file>') for 0..1 UV coordinates / inspect_video for video clips."
        if page < total_pages
        else "Use path='assets:unused' or 'assets:used' for Smart Bins, inspect_video on clips, or inspect_image_grid(path='assets/<file>') for exact UV coordinates."
    )
    return {
        "ok": True,
        "status": "done",
        "summary": (
            f"Asset Board (`assets:{bin_filter}` page {page}/{total_pages}): showing {len(page_imgs)}/{total_filtered} images "
            f"(used={len(used_list)}, unused={len(unused_list)}, videos={len(videos)}, 3d={len(models_3d)}, audio={len(audios)})."
        ),
        "next_step_hint": next_hint,
        "data": bins_data,
        "media": [{"inline_base64": b64, "mime_type": "image/jpeg", "label": f"asset_board_{bin_filter}_p{page}"}],
    }


def _parse_storyboard_rows(md_text: str) -> list[dict[str, Any]]:
    """Parse flexible storyboard beats from storyboard.md: supports BOTH Markdown tables (any column count)
    AND freeform Act/Chapter/Beat heading blocks (`## ...` / `### ...`) for long-form, dialogue, or MV scripts."""
    import re

    rows: list[dict[str, Any]] = []
    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line.startswith("|") or not line.endswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 2:
            continue
        # Skip separator rows (|---|---|) and header rows
        if all(re.fullmatch(r"[:\-\s]+", c or "-") for c in cells):
            continue
        first_low = cells[0].lower().strip("`* ")
        if first_low in ("#", "shot", "scene", "beat", "cảnh", "nhịp", "stt", "id", "time"):
            continue
        idx_label = cells[0].strip("`* ") or f"#{len(rows) + 1}"
        spoken = cells[1] if len(cells) > 1 else ""
        intent = cells[2] if len(cells) > 2 else ""
        media_col = " | ".join(cells[3:]) if len(cells) > 3 else intent
        full_row = " ".join(cells)
        asset_matches = list(dict.fromkeys(re.findall(r"assets/[A-Za-z0-9._/\-]+", full_row)))
        rows.append(
            {
                "id": idx_label,
                "spoken": spoken.strip('"`* '),
                "intent": intent.strip('"`* '),
                "media_col": media_col.strip(),
                "assets": asset_matches,
                "raw": full_row,
            }
        )
    if rows:
        return rows

    # Fallback: flexible heading blocks (`## #1 ...` / `### Cảnh 1 ...` / `### Beat 1 ...`)
    heading_re = re.compile(r"^#{2,4}\s+(.+)$")
    vo_re = re.compile(r"^(?:[-*]\s*)?(?:\*\*)?(?:vo|voiceover|narration|spoken|lời\s*đọc|thoại|nhịp)(?:\*\*)?\s*:\s*(.+)$", re.I)
    intent_re = re.compile(r"^(?:[-*]\s*)?(?:\*\*)?(?:ý\s*đồ|intent|visual|hình|chuyển\s*cảnh|shot)(?:\*\*)?\s*:\s*(.+)$", re.I)
    media_re = re.compile(r"^(?:[-*]\s*)?(?:\*\*)?(?:tư\s*liệu|media|assets?|kho)(?:\*\*)?\s*:\s*(.+)$", re.I)
    blocks: list[tuple[str, list[str]]] = []
    cur_title: str | None = None
    cur_lines: list[str] = []
    for raw_line in md_text.splitlines():
        m = heading_re.match(raw_line.strip())
        if m:
            title_txt = m.group(1).strip()
            if cur_title is not None:
                blocks.append((cur_title, cur_lines))
            cur_title = title_txt
            cur_lines = []
        elif cur_title is not None:
            cur_lines.append(raw_line.strip())
    if cur_title is not None:
        blocks.append((cur_title, cur_lines))

    for title, blines in blocks:
        body = "\n".join(x for x in blines if x)
        if not body:
            continue
        # Skip structural overview headings without beat content or assets
        if title.lower().startswith(("mục đích", "tổng quan", "overview", "góc kể", "style", "mạch storyboard")):
            continue
        spoken_parts: list[str] = []
        intent_parts: list[str] = []
        media_parts: list[str] = []
        for ln in blines:
            if not ln:
                continue
            vm = vo_re.match(ln)
            if vm:
                spoken_parts.append(vm.group(1).strip('"`* '))
                continue
            im = intent_re.match(ln)
            if im:
                intent_parts.append(im.group(1).strip())
                continue
            mm = media_re.match(ln)
            if mm:
                media_parts.append(mm.group(1).strip())
                continue
        full_block = f"{title} {body}"
        asset_matches = list(dict.fromkeys(re.findall(r"assets/[A-Za-z0-9._/\-]+", full_block)))
        rows.append(
            {
                "id": title[:28],
                "spoken": " ".join(spoken_parts) if spoken_parts else title,
                "intent": " ".join(intent_parts) if intent_parts else body[:140],
                "media_col": " | ".join(media_parts) if media_parts else (" ".join(asset_matches) or body[:120]),
                "assets": asset_matches,
                "raw": full_block,
            }
        )
    return rows


def render_storyboard_board(pdir: Path, page_hint: int | None = None) -> dict[str, Any]:
    """Render a sequential #1..#N visual Storyboard Wall (`qc_reports/storyboard_board.jpg`, $0) from storyboard.md."""
    import base64
    import io
    import math
    import os
    import shutil
    import subprocess
    import tempfile

    sb_md_path = pdir / "storyboard.md"
    if not sb_md_path.exists():
        sb_md_path = pdir / "script.md"
    if not sb_md_path.exists():
        return {
            "ok": False,
            "error_code": "NOT_FOUND",
            "summary": "Neither `storyboard.md` nor `script.md` exists yet. Write `storyboard.md` first.",
        }

    md_text = sb_md_path.read_text(encoding="utf-8", errors="replace")
    rows = _parse_storyboard_rows(md_text)
    if not rows:
        return {
            "ok": False,
            "error_code": "EMPTY_STORYBOARD",
            "summary": f"No `#1..#N` markdown table rows found in `{sb_md_path.name}`.",
        }

    # Classify each scene card: READY ('DA CO'), MISSING ('CHUA CO'), GRAPHIC ('DO HOA')
    cards: list[dict[str, Any]] = []
    counts = {"ready": 0, "missing": 0, "graphic": 0}
    for i, r in enumerate(rows):
        raw_upper = r["raw"].upper()
        matched_paths: list[Path] = []
        missing_paths: list[str] = []
        for rel in r["assets"]:
            try:
                fp = safe_resolve(pdir, rel)
                if fp.exists() and fp.is_file():
                    matched_paths.append(fp)
                else:
                    missing_paths.append(rel)
            except Exception:
                missing_paths.append(rel)

        if "CHƯA CÓ" in raw_upper or "CHUA CO" in raw_upper or "MISSING" in raw_upper or missing_paths:
            status = "missing"
        elif matched_paths or "ĐÃ CÓ" in raw_upper or "DA CO" in raw_upper:
            status = "ready" if matched_paths else "missing"
        else:
            status = "graphic"
        counts[status] += 1
        cards.append(
            {
                "index": i + 1,
                "id": r["id"],
                "spoken": r["spoken"],
                "intent": r["intent"],
                "media_col": r["media_col"],
                "status": status,
                "asset_path": matched_paths[0] if matched_paths else None,
                "matched_assets": [mp.relative_to(pdir).as_posix() for mp in matched_paths],
                "missing_assets": missing_paths,
            }
        )

    per_page = 9
    total_pages = max(1, math.ceil(len(cards) / per_page))
    page = max(1, min(total_pages, int(page_hint or 1)))
    page_cards = cards[(page - 1) * per_page : page * per_page]

    meta_out: dict[str, Any] = {
        "source_file": sb_md_path.name,
        "page": page,
        "total_pages": total_pages,
        "total_scenes": len(cards),
        "ready_count": counts["ready"],
        "missing_count": counts["missing"],
        "graphic_count": counts["graphic"],
        "scenes": [
            {
                "index": c["index"],
                "id": c["id"],
                "status": c["status"],
                "asset": c["asset_path"].relative_to(pdir).as_posix() if c["asset_path"] else None,
                "matched_assets": c["matched_assets"],
                "missing_assets": c["missing_assets"],
                "spoken_preview": c["spoken"][:100],
            }
            for c in cards
        ],
    }

    try:
        from PIL import Image, ImageDraw, ImageFont, ImageOps
    except ImportError:
        return {
            "ok": True,
            "status": "done",
            "summary": (
                f"Storyboard inventory ({len(cards)} scenes: {counts['ready']} ready, "
                f"{counts['graphic']} graphic, {counts['missing']} missing; Pillow unavailable for JPEG)."
            ),
            "data": meta_out,
        }

    cols = 3
    rows_n = max(1, math.ceil(len(page_cards) / cols))
    tile_w, tile_h = 390, 270
    img_h = 178
    pad, header_h = 14, 48
    sheet_w = pad + cols * (tile_w + pad)
    sheet_h = header_h + pad + rows_n * (tile_h + pad)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (11, 15, 25))
    draw = ImageDraw.Draw(sheet)

    font_hdr = ImageFont.load_default()
    font_md = ImageFont.load_default()
    font_sm = ImageFont.load_default()
    for fpath in (
        Path(os.environ.get("ONEALL_BRAIN_DIR", "/vol/brain")) / "library" / "fonts" / "BeVietnamPro-Regular.ttf",
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ):
        if fpath.exists():
            try:
                font_hdr = ImageFont.truetype(str(fpath), 15)
                font_md = ImageFont.truetype(str(fpath), 12)
                font_sm = ImageFont.truetype(str(fpath), 11)
                break
            except Exception:
                pass

    draw.text(
        (pad, 14),
        (
            f"STORYBOARD WALL ({sb_md_path.name}) | Page {page}/{total_pages} | "
            f"Scenes: {len(cards)} (READY:{counts['ready']}  GRAPHIC:{counts['graphic']}  MISSING:{counts['missing']})"
        ),
        fill=(248, 250, 252),
        font=font_hdr,
    )

    tmp_dir = Path(tempfile.mkdtemp(prefix="oneall_sb_"))
    try:
        for idx, card in enumerate(page_cards):
            r_i, c_i = divmod(idx, cols)
            x0 = pad + c_i * (tile_w + pad)
            y0 = header_h + pad + r_i * (tile_h + pad)
            status = card["status"]
            border_col = (
                (34, 197, 94) if status == "ready" else ((249, 115, 22) if status == "missing" else (99, 102, 241))
            )
            badge_txt = "DA CO" if status == "ready" else ("CHUA CO" if status == "missing" else "DO HOA")

            draw.rectangle([x0, y0, x0 + tile_w, y0 + tile_h], fill=(20, 26, 40), outline=border_col, width=2)

            thumb_placed = False
            ap: Path | None = card["asset_path"]
            if ap is not None:
                ext = ap.suffix.lower()
                frame_img_path: Path | None = None
                if ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp"):
                    frame_img_path = ap
                elif ext in (".mp4", ".mov", ".webm", ".mkv") and shutil.which("ffmpeg"):
                    out_f = tmp_dir / f"v_{idx}.jpg"
                    proc = subprocess.run(
                        ["ffmpeg", "-y", "-ss", "00:00:01", "-i", str(ap), "-frames:v", "1", "-q:v", "4", str(out_f)],
                        capture_output=True,
                        timeout=12,
                    )
                    if proc.returncode == 0 and out_f.exists():
                        frame_img_path = out_f
                if frame_img_path is not None:
                    try:
                        with Image.open(frame_img_path) as im:
                            fitted = ImageOps.fit(im.convert("RGB"), (tile_w - 4, img_h - 4))
                            sheet.paste(fitted, (x0 + 2, y0 + 2))
                            thumb_placed = True
                    except Exception:
                        thumb_placed = False

            if not thumb_placed:
                bg_fill = (30, 35, 62) if status == "graphic" else (52, 28, 18)
                draw.rectangle([x0 + 2, y0 + 2, x0 + tile_w - 2, y0 + img_h - 2], fill=bg_fill)
                desc = (card["media_col"] or card["intent"] or badge_txt)[:110]
                for li in range(3):
                    chunk = desc[li * 36 : (li + 1) * 36]
                    if chunk:
                        draw.text((x0 + 12, y0 + 48 + li * 20), chunk, fill=(226, 232, 240), font=font_md)

            # Top-left scene # (plus multi-asset badge when >1 media attached) & top-right status badge
            n_media = len(card.get("matched_assets") or [])
            idx_badge = f"#{card['index']} ({n_media}x)" if n_media > 1 else f"#{card['index']}"
            pill_w = 96 if n_media > 1 else 62
            draw.rectangle([x0 + 6, y0 + 6, x0 + 6 + pill_w, y0 + 28], fill=(10, 14, 24))
            draw.text((x0 + 12, y0 + 10), idx_badge, fill=(250, 204, 21), font=font_md)
            draw.rectangle([x0 + tile_w - 82, y0 + 6, x0 + tile_w - 6, y0 + 28], fill=border_col)
            draw.text((x0 + tile_w - 74, y0 + 10), badge_txt, fill=(10, 14, 24), font=font_sm)

            # Spoken line + intent below thumbnail
            sp_txt = (card["spoken"] or "(no speech)")[:92]
            in_txt = (card["intent"] or "")[:50]
            draw.text((x0 + 8, y0 + img_h + 6), sp_txt[:46], fill=(241, 245, 249), font=font_sm)
            if len(sp_txt) > 46:
                draw.text((x0 + 8, y0 + img_h + 24), sp_txt[46:92], fill=(203, 213, 225), font=font_sm)
            if in_txt:
                draw.text((x0 + 8, y0 + img_h + 46), f"-> {in_txt}", fill=(148, 163, 184), font=font_sm)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    raw_bytes = b""
    for q in (86, 76, 66, 54):
        buf = io.BytesIO()
        sheet.save(buf, format="JPEG", quality=q, optimize=True)
        raw_bytes = buf.getvalue()
        if len(raw_bytes) <= 440_000:
            break

    qc_dir = pdir / "qc_reports"
    qc_dir.mkdir(parents=True, exist_ok=True)
    board_name = "storyboard_board.jpg" if page == 1 else f"storyboard_board_p{page}.jpg"
    (qc_dir / board_name).write_bytes(raw_bytes)
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    meta_out["board_path"] = f"qc_reports/{board_name}"
    meta_out["bytes"] = len(raw_bytes)

    return {
        "ok": True,
        "status": "done",
        "summary": (
            f"Storyboard Wall (page {page}/{total_pages}, {len(cards)} scenes): "
            f"{counts['ready']} ready, {counts['graphic']} graphic, {counts['missing']} missing."
        ),
        "next_step_hint": (
            "Fill any MISSING cards, verify image-to-word continuity & sequence #1->#N, run lint_script for Radio Cut Test, then lock voice/beats."
        ),
        "data": meta_out,
        "media": [{"inline_base64": b64, "mime_type": "image/jpeg", "label": f"storyboard_board_p{page}"}],
    }


def _render_image_coordinate_grid(
    pdir: Path,
    rel_path: str,
    crop_uv: list[float] | None = None,
    page_hint: int | None = None,
) -> dict[str, Any]:
    """Render a calibrated 0..1 normalized UV ruler grid over an image asset, or $0 Asset/Storyboard boards."""
    import base64
    import io
    import re

    raw_rel = str(rel_path or "").strip().lstrip("/")
    sb_match = re.match(r"^storyboard(?:#(\d+))?/?$", raw_rel, re.IGNORECASE)
    if sb_match:
        pg = int(sb_match.group(1)) if sb_match.group(1) else page_hint
        return render_storyboard_board(pdir, page_hint=pg)
    if not raw_rel or re.match(r"^assets(?::(?:all|used|unused|low_res))?(?:#\d+)?/?$", raw_rel, re.IGNORECASE):
        return _render_asset_board(pdir, raw_rel or "assets", page_hint=page_hint)
    target = safe_resolve(pdir, raw_rel)
    if not target.exists() and not raw_rel.startswith("assets/"):
        alt = safe_resolve(pdir, f"assets/{raw_rel}")
        if alt.exists():
            target = alt
            raw_rel = f"assets/{raw_rel}"
    if not target.exists() or not target.is_file():
        return {
            "ok": False,
            "error_code": "NOT_FOUND",
            "summary": f"Image not found: `{raw_rel}`.",
        }

    u0, v0, u1, v1 = 0.0, 0.0, 1.0, 1.0
    if isinstance(crop_uv, (list, tuple)) and len(crop_uv) == 4:
        try:
            cu0, cv0, cu1, cv1 = [max(0.0, min(1.0, float(x))) for x in crop_uv]
            if cu1 > cu0 + 0.015 and cv1 > cv0 + 0.015:
                u0, v0, u1, v1 = cu0, cv0, cu1, cv1
        except (TypeError, ValueError):
            pass

    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return {
            "ok": False,
            "error_code": "PILLOW_MISSING",
            "summary": "Pillow is required for inspect_image_grid.",
        }

    with Image.open(target) as raw_im:
        rgb = raw_im.convert("RGB")
        nat_w, nat_h = rgb.size
        px0 = max(0, min(nat_w - 1, int(round(u0 * nat_w))))
        py0 = max(0, min(nat_h - 1, int(round(v0 * nat_h))))
        px1 = max(px0 + 1, min(nat_w, int(round(u1 * nat_w))))
        py1 = max(py0 + 1, min(nat_h, int(round(v1 * nat_h))))
        u0, v0, u1, v1 = px0 / nat_w, py0 / nat_h, px1 / nat_w, py1 / nat_h
        cropped = rgb.crop((px0, py0, px1, py1))

    cw, ch = cropped.size
    suggested_peaks_uv: list[dict[str, Any]] = []
    try:
        probe = cropped.copy()
        probe.thumbnail((120, 120), Image.Resampling.BILINEAR)
        pw, ph = probe.size
        pix = probe.load()
        luma = [
            [0.2126 * pix[x, y][0] + 0.7152 * pix[x, y][1] + 0.0722 * pix[x, y][2] for x in range(pw)]
            for y in range(ph)
        ]
        scored: list[tuple[float, int, int]] = []
        for y in range(2, ph - 2):
            for x in range(2, pw - 2):
                c_val = luma[y][x]
                ring_sum = 0.0
                ring_cnt = 0
                for dy in (-2, 0, 2):
                    for dx in (-2, 0, 2):
                        if dx == 0 and dy == 0:
                            continue
                        ring_sum += luma[y + dy][x + dx]
                        ring_cnt += 1
                contrast = c_val - (ring_sum / max(1, ring_cnt))
                if contrast > 12.0:
                    scored.append((contrast + c_val * 0.15, x, y))
        scored.sort(key=lambda t: t[0], reverse=True)
        for score, sx, sy in scored:
            su = u0 + ((sx + 0.5) / pw) * (u1 - u0)
            sv = v0 + ((sy + 0.5) / ph) * (v1 - v0)
            if all(abs(su - p["u"]) + abs(sv - p["v"]) >= 0.04 * max(u1 - u0, v1 - v0) for p in suggested_peaks_uv):
                suggested_peaks_uv.append(
                    {"u": round(su, 4), "v": round(sv, 4), "salience": round(score, 1)}
                )
            if len(suggested_peaks_uv) >= 3:
                break
    except Exception:
        suggested_peaks_uv = []

    max_dim = 880
    scale = min(max_dim / float(max(1, cw)), max_dim / float(max(1, ch)))
    if scale > 4.0:
        scale = 4.0
    disp_w = max(160, int(round(cw * scale)))
    disp_h = max(160, int(round(ch * scale)))
    resample = Image.Resampling.NEAREST if scale > 1.8 else Image.Resampling.LANCZOS
    disp = cropped.resize((disp_w, disp_h), resample)

    pad_l, pad_t, pad_r, pad_b = 64, 46, 26, 26
    canvas = Image.new("RGB", (disp_w + pad_l + pad_r, disp_h + pad_t + pad_b), (8, 13, 26))
    canvas.paste(disp, (pad_l, pad_t))
    draw = ImageDraw.Draw(canvas, "RGBA")

    font = None
    for fpath in (
        Path("/vol/brain/library/fonts/BeVietnamPro-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ):
        if fpath.exists():
            try:
                font = ImageFont.truetype(str(fpath), 13)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()

    span_u = u1 - u0
    span_v = v1 - v0
    fmt = "{:.3f}" if max(span_u, span_v) < 0.45 else "{:.2f}"
    divs = 10
    for i in range(divs + 1):
        frac = i / float(divs)
        gx = pad_l + int(round(frac * disp_w))
        gy = pad_t + int(round(frac * disp_h))
        u_val = u0 + frac * span_u
        v_val = v0 + frac * span_v
        is_mid = i == 5
        line_col = (245, 158, 11, 150) if is_mid else (56, 189, 248, 120)
        draw.line([(gx, pad_t), (gx, pad_t + disp_h)], fill=line_col, width=1)
        draw.line([(pad_l, gy), (pad_l + disp_w, gy)], fill=line_col, width=1)
        lbl_u = fmt.format(u_val)
        lbl_v = fmt.format(v_val)
        draw.text((max(pad_l - 14, gx - 16), 14), lbl_u, fill=(226, 232, 240, 255), font=font)
        draw.text((8, max(pad_t - 6, gy - 7)), lbl_v, fill=(226, 232, 240, 255), font=font)

    for i in range(divs):
        frac = (i + 0.5) / float(divs)
        gx = pad_l + int(round(frac * disp_w))
        gy = pad_t + int(round(frac * disp_h))
        draw.line([(gx, pad_t), (gx, pad_t + 8)], fill=(255, 255, 255, 140), width=1)
        draw.line([(gx, pad_t + disp_h - 8), (gx, pad_t + disp_h)], fill=(255, 255, 255, 140), width=1)
        draw.line([(pad_l, gy), (pad_l + 8, gy)], fill=(255, 255, 255, 140), width=1)
        draw.line([(pad_l + disp_w - 8, gy), (pad_l + disp_w, gy)], fill=(255, 255, 255, 140), width=1)

    draw.rectangle([pad_l, pad_t, pad_l + disp_w, pad_t + disp_h], outline=(148, 163, 184, 210), width=1)

    raw_bytes = b""
    for q in (86, 76, 66, 54):
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=q, optimize=True)
        raw_bytes = buf.getvalue()
        if len(raw_bytes) <= 420_000:
            break
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    is_cropped = not (u0 <= 1e-4 and v0 <= 1e-4 and u1 >= 0.9999 and v1 >= 0.9999)

    return {
        "ok": True,
        "status": "done",
        "summary": (
            f"Calibrated 0..1 UV grid for `{raw_rel}` ({nat_w}x{nat_h}, "
            f"crop_uv={[round(u0, 3), round(v0, 3), round(u1, 3), round(v1, 3)]})."
        ),
        "next_step_hint": (
            "Pass (u, v) + imgW/imgH directly into FocalImageStage / projectImagePoint / MapLoupe(sourceImage) for 0.0px drift."
            if is_cropped
            else "Read target (u, v) directly from the ruler, or re-run with crop_uv=[u0,v0,u1,v1] for pinpoint accuracy on tiny details."
        ),
        "data": {
            "path": raw_rel,
            "natural_width": nat_w,
            "natural_height": nat_h,
            "aspect_ratio": round(nat_w / float(max(1, nat_h)), 4),
            "crop_uv": [round(u0, 4), round(v0, 4), round(u1, 4), round(v1, 4)],
            "suggested_peaks_uv": suggested_peaks_uv,
            "bytes": len(raw_bytes),
        },
        "media": [{"inline_base64": b64, "mime_type": "image/jpeg", "label": f"uv_grid_{target.stem}"}],
    }


def handle_project_workspace(projects_root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action", "status"))
    projects_root.mkdir(parents=True, exist_ok=True)

    if action == "create":
        raw_id = (
            args.get("project_id") or f"vid_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
        )
        project_id = _normalize_project_id(str(raw_id))
        pdir = safe_resolve(projects_root, project_id)
        pdir.mkdir(parents=True, exist_ok=True)
        for sub in PROJECT_SUBDIRS:
            (pdir / sub).mkdir(exist_ok=True)
        if args.get("brief") is not None:
            (pdir / "brief.json").write_text(
                json.dumps(args["brief"], ensure_ascii=False, indent=2), encoding="utf-8"
            )
        now_iso = _utc_now()
        today_utc = now_iso[:10]
        state_file = pdir / "project_state.json"
        existing_state: dict[str, Any] = {}
        already_existed = state_file.exists()
        if already_existed:
            try:
                raw_st = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(raw_st, dict):
                    existing_state = raw_st
            except Exception:
                existing_state = {}
        dash = build_live_dashboard(pdir)
        state = {
            **existing_state,
            "project_id": project_id,
            "schema_version": "13.0",
            "phase": dash["stage"] if already_existed else "step_1_intake",
            "version": int(existing_state.get("version") or 1),
            "created_at": existing_state.get("created_at") or now_iso,
            "updated_at": now_iso,
            "job_ids": list(existing_state.get("job_ids") or []),
            "handoff_note": str(existing_state.get("handoff_note") or ""),
        }
        state["resume_brief"] = build_resume_brief(pdir, state)
        state_file.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return {
            "ok": True,
            "summary": (
                f"Opened existing project `{project_id}` (schema_version=13.0, server_date_utc={today_utc})."
                if already_existed
                else f"Created blank-slate project `{project_id}` (schema_version=13.0, server_date_utc={today_utc})."
            ),
            "next_step_hint": dash["suggested_next"] if already_existed else "Step 1-2: Scout facts/visual handles as needed, then write `script.md` and proceed to assets & master clock.",
            "data": {
                "project_id": project_id,
                "schema_version": "13.0",
                "already_existed": already_existed,
                "server_date_utc": today_utc,
                "server_datetime_utc": now_iso,
                "resume_brief": state["resume_brief"],
                "dashboard": dash,
            },
            "mutated": True,
        }

    if action == "list_projects":
        items: list[dict[str, Any]] = []
        for entry in projects_root.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            st_file = entry / "project_state.json"
            st: dict[str, Any] = {}
            if st_file.exists():
                try:
                    raw = json.loads(st_file.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        st = raw
                except Exception:
                    st = {}
            items.append(
                {
                    "project_id": entry.name,
                    "schema_version": st.get("schema_version", "unknown"),
                    "phase": st.get("phase", "unknown"),
                    "created_at": st.get("created_at"),
                    "updated_at": st.get("updated_at") or st.get("created_at") or "",
                    "has_trace": (entry / "run_trace.jsonl").exists(),
                    "has_final_mp4": (entry / "final.mp4").exists(),
                }
            )
        items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
        return {
            "ok": True,
            "summary": f"{len(items)} project(s) on Volume (showing up to 30).",
            "data": {"projects": items[:30], "total_count": len(items)},
        }

    project_id = _normalize_project_id(str(args.get("project_id", "")))
    pdir = safe_resolve(projects_root, project_id)
    if not pdir.exists():
        return {
            "ok": False,
            "summary": f"Project `{project_id}` not found.",
            "error_code": "NOT_FOUND",
            "next_step_hint": f"Call project_workspace(action='create', project_id='{project_id}') first, or verify project_id.",
        }

    state_file = pdir / "project_state.json"
    state = (
        json.loads(state_file.read_text(encoding="utf-8"))
        if state_file.exists()
        else {"project_id": project_id, "schema_version": "6.0"}
    )

    if action in ("open", "status"):
        dash = build_live_dashboard(pdir)
        state["phase"] = dash["stage"]
        state["resume_brief"] = build_resume_brief(pdir, state)
        return {
            "ok": True,
            "summary": state["resume_brief"],
            "next_step_hint": dash["suggested_next"],
            "data": {
                "state": state,
                "dashboard": dash,
                "server_date_utc": _utc_now()[:10],
            },
        }

    if action == "list_files":
        files = [
            {"path": p.relative_to(pdir).as_posix(), "size_bytes": p.stat().st_size}
            for p in sorted(pdir.rglob("*"))
            if p.is_file()
        ]
        return {
            "ok": True,
            "summary": f"{len(files)} files in `{project_id}`.",
            "data": {"files": files[:100]},
        }

    if action == "read_file":
        target = safe_resolve(pdir, str(args.get("path", "")))
        if not target.exists() or not target.is_file():
            return {
                "ok": False,
                "summary": f"File not found: {args.get('path')}",
                "error_code": "NOT_FOUND",
            }
        text = target.read_text(encoding="utf-8", errors="replace")
        all_lines = text.splitlines()
        total_lines = len(all_lines)
        start_line = args.get("start_line")
        end_line = args.get("end_line")
        if start_line is not None or end_line is not None:
            s_idx = max(1, int(start_line or 1))
            e_idx = min(total_lines, int(end_line or total_lines)) if total_lines > 0 else 0
            sliced_lines = all_lines[s_idx - 1 : e_idx] if e_idx >= s_idx else []
            chunk = "\n".join(f"{s_idx + i}: {ln}" for i, ln in enumerate(sliced_lines))
            truncated = len(chunk) > 7600 or e_idx < total_lines
            return {
                "ok": True,
                "summary": f"Read `{args.get('path')}` lines {s_idx}-{e_idx}/{total_lines} ({len(chunk)} chars).",
                "data": {
                    "path": args.get("path"),
                    "start_line": s_idx,
                    "end_line": e_idx,
                    "total_lines": total_lines,
                    "content": chunk[:7600],
                    "truncated": truncated,
                },
            }
        return {
            "ok": True,
            "summary": f"Read `{args.get('path')}` ({len(text)} chars, {total_lines} lines).",
            "data": {
                "path": args.get("path"),
                "total_lines": total_lines,
                "content": text[:7600],
                "truncated": len(text) > 7600,
            },
        }

    if action == "write_file":
        rel = str(args.get("path", ""))
        target = safe_resolve(pdir, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        content = str(args.get("content", ""))
        target.write_text(content, encoding="utf-8")
        state["updated_at"] = _utc_now()
        state["resume_brief"] = build_resume_brief(pdir, state)
        state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        data_out: dict[str, Any] = {"path": rel, "bytes": len(content.encode("utf-8"))}
        summary_note = ""
        if rel.replace("\\", "/").lstrip("/") == "choreography.json":
            try:
                from modal_studio.engines import choreography as _choreo_mod

                cs = _choreo_mod.compile_choreography(pdir)
                data_out["compiled_score"] = cs
                unres = cs.get("unresolved_anchors") or []
                if unres:
                    summary_note = f" WARNING: {len(unres)} unresolved anchor(s): {unres[:3]}"
            except Exception as exc:
                data_out["compiled_score_error"] = str(exc)[:220]
        return {
            "ok": True,
            "summary": f"Wrote `{rel}` ({len(content)} chars).{summary_note}",
            "data": data_out,
            "mutated": True,
        }

    if action == "batch_write":
        files_list = args.get("files")
        if not isinstance(files_list, list) or not files_list:
            return {
                "ok": False,
                "error_code": "INVALID_FILES",
                "summary": "batch_write requires a non-empty `files` array of {path, content} objects.",
                "next_step_hint": "Pass files=[{path: 'design_tokens.json', content: '...'}, {path: 'storyboard.json', content: '...'}].",
            }
        if len(files_list) > 30:
            return {
                "ok": False,
                "error_code": "TOO_MANY_FILES",
                "summary": f"batch_write received {len(files_list)} files; max is 30 per call.",
                "next_step_hint": "Split into batches of <= 30 files.",
            }
        written: list[dict[str, Any]] = []
        # Validate every path before writing any file.
        resolved_items: list[tuple[str, Path, str]] = []
        for idx, entry in enumerate(files_list):
            if not isinstance(entry, dict) or not str(entry.get("path") or "").strip():
                return {
                    "ok": False,
                    "error_code": "INVALID_FILE_ENTRY",
                    "summary": f"files[{idx}] is missing a non-empty `path` string.",
                    "next_step_hint": "Ensure every item in `files` is {path: string, content: string}.",
                }
            rel = str(entry["path"]).strip()
            target = safe_resolve(pdir, rel)
            resolved_items.append((rel, target, str(entry.get("content") or "")))
        for rel, target, content in resolved_items:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written.append({"path": rel, "bytes": len(content.encode("utf-8"))})
        state["updated_at"] = _utc_now()
        state["resume_brief"] = build_resume_brief(pdir, state)
        state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        bw_data: dict[str, Any] = {"written": written, "count": len(written)}
        bw_note = ""
        if any(str(w["path"]).replace("\\", "/").lstrip("/") == "choreography.json" for w in written):
            try:
                from modal_studio.engines import choreography as _choreo_mod

                cs = _choreo_mod.compile_choreography(pdir)
                bw_data["compiled_score"] = cs
                unres = cs.get("unresolved_anchors") or []
                if unres:
                    bw_note = f" WARNING: {len(unres)} unresolved anchor(s): {unres[:3]}"
            except Exception as exc:
                bw_data["compiled_score_error"] = str(exc)[:220]
        return {
            "ok": True,
            "summary": f"Batch wrote {len(written)} file(s) in `{project_id}`.{bw_note}",
            "next_step_hint": "Run timeline_otio(action='preflight') if TSX scenes were written, or audio_and_timing / render_scenes.",
            "data": bw_data,
            "mutated": True,
        }

    if action == "patch_file":
        rel = str(args.get("path", ""))
        target = safe_resolve(pdir, rel)
        existing = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
        patch = args.get("patch") or {}
        if not isinstance(existing, dict) or not isinstance(patch, dict):
            return {"ok": False, "summary": "patch_file requires JSON object target and patch."}
        existing.update(patch)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        state["updated_at"] = _utc_now()
        state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "summary": f"Patched `{rel}` ({list(patch.keys())}).", "mutated": True}

    if action == "patch_text":
        rel = str(args.get("path", ""))
        target = safe_resolve(pdir, rel)
        if not target.exists() or not target.is_file():
            return {
                "ok": False,
                "error_code": "NOT_FOUND",
                "summary": f"File not found for patch_text: `{rel}`.",
            }
        edits = args.get("edits")
        if not isinstance(edits, list) or not edits:
            return {
                "ok": False,
                "error_code": "INVALID_EDITS",
                "summary": "patch_text requires a non-empty `edits` array of {target, replacement}.",
            }
        src = target.read_text(encoding="utf-8")
        missing: list[int] = []
        for idx, ed in enumerate(edits):
            if not isinstance(ed, dict) or not str(ed.get("target") or ""):
                missing.append(idx)
                continue
            if str(ed["target"]) not in src:
                missing.append(idx)
        if missing:
            return {
                "ok": False,
                "error_code": "TARGET_NOT_FOUND",
                "summary": f"patch_text aborted (atomic): target snippet(s) not found at index {missing} in `{rel}`.",
                "next_step_hint": "Call read_file with start_line/end_line to inspect exact text before retrying patch_text.",
            }
        replacements = 0
        updated_src = src
        for idx, ed in enumerate(edits):
            tgt = str(ed["target"])
            rep = str(ed.get("replacement") or "")
            count = updated_src.count(tgt)
            if count == 0:
                return {
                    "ok": False,
                    "error_code": "OVERLAPPING_EDIT",
                    "summary": f"patch_text aborted (atomic): edit[{idx}] no longer matched after earlier edits in `{rel}`.",
                    "next_step_hint": "Combine overlapping edits into a single edit or re-read lines with read_file.",
                }
            updated_src = updated_src.replace(tgt, rep)
            replacements += count
        src = updated_src
        target.write_text(src, encoding="utf-8")
        state["updated_at"] = _utc_now()
        state["resume_brief"] = build_resume_brief(pdir, state)
        state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        data_out: dict[str, Any] = {
            "path": rel,
            "edits_applied": len(edits),
            "replacements": replacements,
            "total_lines": len(src.splitlines()),
        }
        pt_note = ""
        if rel.replace("\\", "/").lstrip("/") == "choreography.json":
            try:
                from modal_studio.engines import choreography as _choreo_mod

                cs = _choreo_mod.compile_choreography(pdir)
                data_out["compiled_score"] = cs
                unres = cs.get("unresolved_anchors") or []
                if unres:
                    pt_note = f" WARNING: {len(unres)} unresolved anchor(s): {unres[:3]}"
            except Exception as exc:
                data_out["compiled_score_error"] = str(exc)[:220]
        return {
            "ok": True,
            "summary": f"Patched `{rel}` ({len(edits)} edit(s), {replacements} replacement(s)).{pt_note}",
            "data": data_out,
            "mutated": True,
        }

    if action == "inspect_image_grid":
        page_hint = args.get("start_line")
        return _render_image_coordinate_grid(
            pdir,
            str(args.get("path") or ""),
            args.get("crop_uv") if isinstance(args.get("crop_uv"), (list, tuple)) else None,
            page_hint=int(page_hint) if isinstance(page_hint, int) else None,
        )

    if action == "relay_handoff":
        state["handoff_note"] = str(args.get("handoff_note", ""))
        state["updated_at"] = _utc_now()
        state["resume_brief"] = build_resume_brief(pdir, state)
        state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "ok": True,
            "summary": f"Handoff saved for `{project_id}`.",
            "data": {"resume_brief": state["resume_brief"]},
            "mutated": True,
        }

    if action == "trace_report":
        from modal_studio.engines import run_trace as _trace_mod

        report = _trace_mod.summarize_project_trace(pdir)
        return {
            "ok": True,
            "summary": (
                f"Trace `{project_id}`: {report['event_count']} events | "
                f"wall={report['total_wall_s']}s | compute={report['total_tool_compute_s']}s | "
                f"cost=${report['total_cost_usd']:.6f}"
                if report["has_trace"]
                else f"No `run_trace.jsonl` recorded yet for `{project_id}`."
            ),
            "data": report,
        }

    if action == "delete":
        shutil.rmtree(pdir)
        return {"ok": True, "summary": f"Deleted project `{project_id}`.", "mutated": True}

    return {
        "ok": False,
        "summary": (
            f"Unsupported workspace action: `{action}`. Valid actions: "
            "create, open, status, list_projects, list_files, read_file, write_file, batch_write, "
            "patch_file, patch_text, inspect_image_grid, relay_handoff, trace_report, delete."
        ),
        "error_code": "BAD_ACTION",
        "next_step_hint": "Retry with one of the valid actions listed above.",
    }


def handle_studio_knowledge(brain_root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action", "list"))
    scope = str(args.get("scope", "skills"))
    brain_root.mkdir(parents=True, exist_ok=True)

    scope_map = {
        "skills": brain_root / "skills",
        "library": brain_root / "library",
        "providers": brain_root / "providers.json",
    }
    if scope not in scope_map:
        return {
            "ok": False,
            "summary": f"Unknown scope: `{scope}`. Valid scopes: skills, library, providers.",
            "error_code": "BAD_SCOPE",
            "next_step_hint": "Retry with scope='skills', 'library', or 'providers'.",
        }

    root_target = scope_map[scope]
    rel = str(args.get("path", "") or "")

    if action == "list":
        if root_target.is_file():
            return {
                "ok": True,
                "summary": f"{scope} file available.",
                "data": {"files": [root_target.name]},
            }
        if not root_target.exists():
            return {
                "ok": True,
                "summary": f"{scope} is empty (seed not loaded yet).",
                "data": {"files": []},
            }
        files = [
            p.relative_to(root_target).as_posix()
            for p in sorted(root_target.rglob("*"))
            if p.is_file()
        ]
        return {
            "ok": True,
            "summary": f"{len(files)} entries in `{scope}`.",
            "data": {"files": files[:100]},
        }

    target = (
        root_target
        if root_target.name.endswith((".md", ".json")) and not rel
        else safe_resolve(root_target, rel)
    )

    if action == "read":
        if not target.exists():
            return {
                "ok": False,
                "summary": f"`{scope}/{rel}` not found.",
                "error_code": "NOT_FOUND",
            }
        text = target.read_text(encoding="utf-8", errors="replace")
        return {
            "ok": True,
            "summary": f"Read `{scope}/{rel}` ({len(text)} chars).",
            "data": {"content": text[:8000]},
        }

    if action in ("write", "append"):
        target.parent.mkdir(parents=True, exist_ok=True)
        content = str(args.get("content", ""))
        if action == "append" and target.exists():
            target.write_text(target.read_text(encoding="utf-8") + "\n" + content, encoding="utf-8")
        else:
            target.write_text(content, encoding="utf-8")
        return {
            "ok": True,
            "summary": f"{action} `{scope}/{rel}` ({len(content)} chars).",
            "mutated": True,
        }

    return {
        "ok": False,
        "summary": f"Unsupported knowledge action: `{action}`. Valid actions: list, read, write, append.",
        "error_code": "BAD_ACTION",
        "next_step_hint": "Retry with action='list', 'read', 'write', or 'append'.",
    }
