"""studio-visual worker: Remotion v4, 3-mode Preview (lookdev/av_review/motion_burst), SHA-256 Cache."""

from __future__ import annotations

import base64
import collections
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from modal_studio.config import BRAIN_MOUNT, PROJECTS_MOUNT, SAFE_ZONES, estimate_cost_usd
from modal_studio.engines import choreography, director_xray, net_safety, visual_utils, workspace
from modal_studio.r2_storage import upload_file

REMOTION_BASE = Path(os.environ.get("ONEALL_REMOTION_BASE", "/opt/remotion_base"))
HELPER_MJS = str(REMOTION_BASE / "render_helper.mjs")



def _run_node_helper(args: list[str], timeout_s: int = 240) -> dict[str, Any]:
    proc = subprocess.Popen(
        ["node", HELPER_MJS, *args],
        cwd=str(REMOTION_BASE),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout_chunks: list[str] = []
    stderr_tail: collections.deque[str] = collections.deque(maxlen=80)

    def _drain_stdout() -> None:
        if proc.stdout is not None:
            stdout_chunks.append(proc.stdout.read())

    def _drain_stderr() -> None:
        if proc.stderr is not None:
            for line in proc.stderr:
                stderr_tail.append(line)
                sys.stderr.write(line)
                sys.stderr.flush()

    t_out = threading.Thread(target=_drain_stdout, daemon=True)
    t_err = threading.Thread(target=_drain_stderr, daemon=True)
    t_out.start()
    t_err.start()
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.wait()
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        tail = "".join(stderr_tail)[-1500:] or "".join(stdout_chunks)[-1000:]
        raise RuntimeError(f"render_helper timed out after {timeout_s}s: {tail}") from exc
    t_out.join(timeout=5)
    t_err.join(timeout=5)
    stdout_text = "".join(stdout_chunks)
    stderr_text = "".join(stderr_tail)
    if proc.returncode != 0:
        raise RuntimeError(
            f"render_helper failed ({proc.returncode}): {stderr_text[-1200:] or stdout_text[-1200:]}"
        )
    last_line = [ln for ln in stdout_text.splitlines() if ln.strip()][-1]
    return json.loads(last_line)


def _compress_jpeg_b64(img: Any, max_bytes: int = 440_000) -> tuple[bytes, str]:
    for q in (84, 72, 60, 48, 36):
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=q, optimize=True)
        raw = buf.getvalue()
        if len(raw) <= max_bytes:
            return raw, base64.b64encode(raw).decode("ascii")
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=30, optimize=True)
    raw = buf.getvalue()
    return raw, base64.b64encode(raw).decode("ascii")


def _compose_anchor_grid_strip(
    frame_paths: list[Path],
    labels: list[str],
    safe_zone: str,
    grid_size: str,
    out_jpg: Path,
    draw_grid: bool = False,
) -> tuple[Path, str]:
    from PIL import Image, ImageDraw

    n_grid = 6 if grid_size == "6x6" else 4
    sz = SAFE_ZONES.get(safe_zone, SAFE_ZONES["universal_9x16"])
    tiles = []
    for fpath, label in zip(frame_paths, labels, strict=False):
        im = Image.open(fpath).convert("RGB")
        tw, th = im.size
        if tw > 360:
            scale = 360 / tw
            im = im.resize((360, max(120, int(th * scale))))
            tw, th = im.size
        draw = ImageDraw.Draw(im)
        if draw_grid:
            cw, ch = tw / n_grid, th / n_grid
            for r in range(n_grid):
                for c in range(n_grid):
                    x0, y0 = int(c * cw), int(r * ch)
                    x1, y1 = int((c + 1) * cw), int((r + 1) * ch)
                    draw.rectangle([x0, y0, x1, y1], outline=(148, 163, 184), width=1)
                    draw.text((x0 + 4, y0 + 2), visual_utils.grid_label(c, r), fill=(226, 232, 240))
            sx, sy = tw / sz["width"], th / sz["height"]
            sz_left = sz["left"] * sx
            sz_top = sz["top"] * sy
            sz_right = (sz["width"] - sz["right"]) * sx
            sz_bottom = (sz["height"] - sz["bottom"]) * sy
            draw.rectangle([sz_left, sz_top, sz_right, sz_bottom], outline=(255, 64, 64), width=2)
            if safe_zone.endswith("9x16") or safe_zone == "portrait_4x5":
                cap_y = sz_bottom - 185 * sy
                if cap_y > sz_top + 16:
                    dash_x = sz_left + 2
                    while dash_x < sz_right - 2:
                        draw.line([(dash_x, cap_y), (min(dash_x + 8, sz_right - 2), cap_y)], fill=(250, 204, 21), width=1)
                        dash_x += 14
                    draw.text((sz_left + 4, cap_y + 2), "Caption Zone", fill=(250, 204, 21))
        draw.rectangle([0, th - 26, tw, th], fill=(10, 14, 24))
        draw.text((8, th - 20), label, fill=(250, 204, 21))
        tiles.append(im)

    gap = 8
    total_w = sum(t.width for t in tiles) + gap * max(0, len(tiles) - 1)
    max_h = max(t.height for t in tiles)
    strip = Image.new("RGB", (total_w, max_h), (12, 16, 24))
    x = 0
    for t in tiles:
        strip.paste(t, (x, 0))
        x += t.width + gap

    raw, b64 = _compress_jpeg_b64(strip)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw)
    return out_jpg, b64


def _spoken_context_at(words: list[dict[str, Any]], t_sec: float, window_s: float = 1.6) -> str:
    """Return a compact snippet of spoken words overlapping [t_sec - 0.45*w, t_sec + 0.55*w]."""
    lo = t_sec - window_s * 0.45
    hi = t_sec + window_s * 0.55
    hits: list[str] = []
    for w in words:
        if not isinstance(w, dict):
            continue
        try:
            ws = float(w.get("start", 0.0) or 0.0)
            we = float(w.get("end", ws + 0.1) or (ws + 0.1))
        except (TypeError, ValueError):
            continue
        if we >= lo and ws <= hi:
            tok = str(w.get("word") or "").strip()
            if tok:
                hits.append(tok)
                if len(hits) >= 8:
                    break
    if not hits:
        return "[silence / ambient]"
    line = " ".join(hits)
    return line if len(line) <= 52 else (line[:49].rstrip() + "...")


def _load_unicode_pill_font(size: int = 12) -> tuple[Any, bool]:
    """Load a Vietnamese-capable TrueType font when available; fall back to Pillow bitmap font."""
    from PIL import ImageFont

    candidates = (
        Path(BRAIN_MOUNT) / "library" / "fonts" / "BeVietnamPro-Regular.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
    )
    for fp in candidates:
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size), True
            except Exception:
                continue
    return ImageFont.load_default(), False


def _ascii_fold_label(text: str) -> str:
    import unicodedata

    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.replace("đ", "d").replace("Đ", "D")


def _compose_overview_board(
    frame_paths: list[Path],
    labels: list[str],
    out_jpg: Path,
    sublabels: list[str] | None = None,
) -> tuple[Path, str]:
    """Build a clean, clutter-free side-by-side board of all scene midpoints (no grid/Safe Zone)."""
    from PIL import Image, ImageDraw

    has_sub = sublabels is not None and len(sublabels) == len(frame_paths)
    sub_font, is_ttf = _load_unicode_pill_font(12) if has_sub else (None, False)
    bar_h = 26

    tiles = []
    for idx, (fpath, label) in enumerate(zip(frame_paths, labels, strict=False)):
        im = Image.open(fpath).convert("RGB")
        tw, th = im.size
        if tw > 320:
            scale = 320 / tw
            im = im.resize((320, max(120, int(th * scale))))
            tw, th = im.size
        if has_sub and sublabels is not None:
            canvas = Image.new("RGB", (tw, th + bar_h), (10, 14, 24))
            canvas.paste(im, (0, 0))
            im = canvas
        draw = ImageDraw.Draw(im)
        pill_w = min(tw - 16, max(96, len(label) * 7 + 16))
        draw.rectangle([8, 8, 8 + pill_w, 30], fill=(10, 14, 24))
        draw.text((14, 13), label[:26], fill=(250, 204, 21))
        if has_sub and sublabels is not None:
            raw_sub = str(sublabels[idx] or "").strip()
            disp_sub = raw_sub if is_ttf else _ascii_fold_label(raw_sub)
            max_chars = max(20, (tw - 16) // 7)
            if len(disp_sub) > max_chars:
                disp_sub = disp_sub[: max_chars - 3].rstrip() + "..."
            draw.text((8, th + 6), disp_sub, fill=(226, 232, 240), font=sub_font)
        tiles.append(im)

    n = len(tiles)
    cols = 2 if n <= 2 else (3 if n <= 6 else 4)
    rows = (n + cols - 1) // cols
    gap = 10
    cell_w = max(t.width for t in tiles)
    cell_h = max(t.height for t in tiles)
    board = Image.new(
        "RGB",
        (cols * cell_w + (cols + 1) * gap, rows * cell_h + (rows + 1) * gap),
        (10, 14, 22),
    )
    for idx, t in enumerate(tiles):
        r, c = divmod(idx, cols)
        x = gap + c * (cell_w + gap) + (cell_w - t.width) // 2
        y = gap + r * (cell_h + gap) + (cell_h - t.height) // 2
        board.paste(t, (x, y))
    raw, b64 = _compress_jpeg_b64(board)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw)
    return out_jpg, b64


def _collect_transition_seams(pdir: Path, total_s: float, fps: int = 30) -> list[float]:
    """Collect real beat/act transition seam timestamps from choreography.json, _score.ts, segments_meta.json, or ContinuityTrack TSX."""
    seams: list[float] = []
    choreo_file = pdir / "choreography.json"
    if choreo_file.exists():
        try:
            raw_ch = json.loads(choreo_file.read_text(encoding="utf-8"))
            if isinstance(raw_ch, dict):
                raw_beats = [b for b in (raw_ch.get("beats") or []) if isinstance(b, dict)]
                explicit_starts = [
                    float(b["start_s"])
                    for b in raw_beats
                    if isinstance(b.get("start_s"), (int, float))
                ]
                if len(explicit_starts) > 1:
                    seams = sorted({round(t, 2) for t in explicit_starts if 0.3 < t < total_s - 0.3})
            if not seams:
                comp_tr = choreography.compile_choreography(pdir)
                if comp_tr.get("beat_count", 0) > 1 and (pdir / "scenes_src" / "_score.ts").exists():
                    sc_txt = (pdir / "scenes_src" / "_score.ts").read_text(encoding="utf-8")
                    starts = [float(x) for x in re.findall(r'"start"\s*:\s*([0-9]+(?:\.[0-9]+)?)', sc_txt)]
                    seams = sorted({round(t, 2) for t in starts if 0.3 < t < total_s - 0.3})
        except Exception:
            seams = []
    if not seams:
        # Fallback: parse explicit ContinuityTrack seams from top-level scenes_src/*.tsx
        # Supports both Whisper-anchored startFrame/startSec and legacy durationInFrames.
        scenes_dir = pdir / "scenes_src"
        if scenes_dir.exists():
            safe_fps = max(1, int(fps or 30))
            for tsx in sorted(scenes_dir.glob("*.tsx")):
                if tsx.name.startswith("_"):
                    continue
                try:
                    txt = tsx.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    continue
                if "ContinuityTrack" not in txt:
                    continue
                found: list[float] = []
                # 1. Explicit numeric startSec / startFrame
                for m_sec in re.finditer(r"\bstartSec\s*:\s*([0-9]+(?:\.[0-9]+)?)", txt):
                    t_s = float(m_sec.group(1))
                    if 0.3 < t_s < total_s - 0.3:
                        found.append(round(t_s, 2))
                for m_fr in re.finditer(r"\bstartFrame\s*:\s*(\d+)", txt):
                    t_s = int(m_fr.group(1)) / float(safe_fps)
                    if 0.3 < t_s < total_s - 0.3:
                        found.append(round(t_s, 2))
                # 2. Whisper-anchored startFrame: atWord("...") or segmentRange(i)
                if not found and ("atWord(" in txt or "segmentRange(" in txt):
                    wt_file = pdir / "audio" / "word_timestamps.json"
                    wt_words = (
                        json.loads(wt_file.read_text(encoding="utf-8")).get("words", [])
                        if wt_file.exists()
                        else []
                    )
                    seg_file = pdir / "audio" / "segments_meta.json"
                    seg_items: list[dict[str, Any]] = []
                    if seg_file.exists():
                        seg_raw = json.loads(seg_file.read_text(encoding="utf-8"))
                        seg_items = seg_raw if isinstance(seg_raw, list) else (seg_raw.get("segments") or [])
                    for m_aw in re.finditer(r'\bstartFrame\s*:\s*atWord\(\s*["\']([^"\']+)["\']', txt):
                        needle_parts = [_ascii_fold_label(p).lower() for p in m_aw.group(1).split() if p.strip()]
                        if needle_parts and wt_words:
                            norm_words = [
                                _ascii_fold_label(str(w.get("word", ""))).lower().strip(".,!?;:\"'()-")
                                for w in wt_words
                            ]
                            for wi in range(0, len(norm_words) - len(needle_parts) + 1):
                                if all(norm_words[wi + j] == needle_parts[j] for j in range(len(needle_parts))):
                                    t_s = float(wt_words[wi].get("start", 0.0) or 0.0)
                                    if 0.3 < t_s < total_s - 0.3:
                                        found.append(round(t_s, 2))
                                    break
                    for m_sr in re.finditer(r"\bstartFrame\s*:\s*segmentRange\(\s*(\d+)\s*\)", txt):
                        s_idx = int(m_sr.group(1))
                        for sg in seg_items:
                            if isinstance(sg, dict) and int(sg.get("index", -1)) == s_idx:
                                t_s = float(sg.get("start_s", sg.get("start", 0.0)) or 0.0)
                                if 0.3 < t_s < total_s - 0.3:
                                    found.append(round(t_s, 2))
                                break
                # 3. Legacy durationInFrames accumulation
                if not found:
                    durs = [int(x) for x in re.findall(r"\bdurationInFrames\s*:\s*(\d+)", txt)]
                    if len(durs) > 1:
                        acc = 0.0
                        for d_f in durs[:-1]:
                            acc += d_f / float(safe_fps)
                            if 0.3 < acc < total_s - 0.3:
                                found.append(round(acc, 2))
                if found:
                    seams = sorted(set(found))
                    break
    if not seams:
        seg_file = pdir / "audio" / "segments_meta.json"
        if seg_file.exists():
            try:
                seg_raw = json.loads(seg_file.read_text(encoding="utf-8"))
                segs = seg_raw if isinstance(seg_raw, list) else (seg_raw.get("segments") or [])
                starts = [
                    float(sg.get("start_s", sg.get("start", 0.0)) or 0.0)
                    for sg in segs
                    if isinstance(sg, dict)
                ]
                seams = sorted({round(t, 2) for t in starts if 0.3 < t < total_s - 0.3})
            except Exception:
                seams = []
    return seams


def _nudge_settled_timestamps(
    sample_times: list[float],
    seam_times: list[float],
    total_s: float,
    window_s: float = 0.25,
    nudge_s: float = 0.35,
) -> list[float]:
    """Avoid landing auto timeline_strip samples mid-transition so AI inspects settled frames."""
    if not seam_times:
        return sample_times
    out: list[float] = []
    for t in sample_times:
        adj = t
        for sm in seam_times:
            if abs(adj - sm) <= window_s:
                cand = min(total_s - 0.1, sm + nudge_s)
                if cand > 0.05:
                    adj = round(cand, 2)
                break
        out.append(adj)
    return out


def _compose_transition_seam_board(
    rows_frames: list[list[Path]],
    row_labels: list[str],
    seam_titles: list[str],
    out_jpg: Path,
) -> tuple[Path, str]:
    """Compose stacked 4-column seam micro-strips ([-6f | -1f | +2f | +8f]) for motion continuity review."""
    from PIL import Image, ImageDraw

    gap = 6
    row_gap = 12
    row_imgs: list[Any] = []
    for fpaths, col_labels, title in zip(rows_frames, row_labels, seam_titles, strict=False):
        tiles = []
        for fpath, lbl in zip(fpaths, col_labels, strict=False):
            im = Image.open(fpath).convert("RGB")
            tw, th = im.size
            if tw > 220:
                sc = 220 / tw
                im = im.resize((220, max(90, int(th * sc))))
                tw, th = im.size
            draw = ImageDraw.Draw(im)
            draw.rectangle([0, th - 22, tw, th], fill=(10, 14, 24))
            draw.text((6, th - 17), lbl[:20], fill=(250, 204, 21))
            tiles.append(im)
        if not tiles:
            continue
        rw = sum(t.width for t in tiles) + gap * max(0, len(tiles) - 1)
        rh = max(t.height for t in tiles) + 24
        row = Image.new("RGB", (rw, rh), (12, 16, 24))
        ImageDraw.Draw(row).text((6, 5), title[:80], fill=(148, 226, 213))
        x = 0
        for t in tiles:
            row.paste(t, (x, 24))
            x += t.width + gap
        row_imgs.append(row)

    total_w = max((r.width for r in row_imgs), default=400) + 16
    total_h = sum(r.height for r in row_imgs) + row_gap * max(0, len(row_imgs) - 1) + 16
    board = Image.new("RGB", (total_w, max(120, total_h)), (8, 11, 18))
    y = 8
    for r in row_imgs:
        board.paste(r, (8, y))
        y += r.height + row_gap
    raw, b64 = _compress_jpeg_b64(board)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw)
    return out_jpg, b64


def _mean_rgb_delta(path_a: Path, path_b: Path) -> float:
    """Fast downsampled mean absolute RGB difference (0..255) between two rendered frames."""
    import numpy as np
    from PIL import Image

    a = np.asarray(Image.open(path_a).convert("RGB").resize((120, 120)), dtype=np.float32)
    b = np.asarray(Image.open(path_b).convert("RGB").resize((120, 120)), dtype=np.float32)
    return round(float(np.mean(np.abs(a - b))), 2)


def _compose_clean_lookdev(
    frame_paths: list[Path],
    labels: list[str],
    out_jpg: Path,
) -> tuple[Path, str]:
    """Build a crisp, unobstructed Look-Dev sheet (no Safe Zone box or coordinate grid)."""
    from PIL import Image, ImageDraw

    tiles = []
    max_w = 540 if len(frame_paths) == 1 else 360
    for fpath, label in zip(frame_paths, labels, strict=False):
        im = Image.open(fpath).convert("RGB")
        tw, th = im.size
        if tw > max_w:
            scale = max_w / tw
            im = im.resize((max_w, max(120, int(th * scale))))
            tw, th = im.size
        draw = ImageDraw.Draw(im)
        pill_w = min(tw - 16, max(72, len(label) * 7 + 16))
        draw.rectangle([8, 8, 8 + pill_w, 28], fill=(8, 12, 20))
        draw.text((14, 12), label[:32], fill=(226, 232, 240))
        tiles.append(im)

    gap = 10
    total_w = sum(t.width for t in tiles) + gap * max(0, len(tiles) - 1)
    max_h = max(t.height for t in tiles)
    sheet = Image.new("RGB", (total_w, max_h), (8, 12, 20))
    x = 0
    for t in tiles:
        sheet.paste(t, (x, (max_h - t.height) // 2))
        x += t.width + gap

    raw, b64 = _compress_jpeg_b64(sheet)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw)
    return out_jpg, b64


def _resolve_av_review_audio_source(pdir: Path) -> Path | None:
    """Prefer Radio Cut audio/master_mix.wav, else fall back to dialogue or music track."""
    audio_dir = pdir / "audio"
    for name in (
        "master_mix.wav",
        "voice_enhanced.wav",
        "narration.wav",
        "voice_raw.wav",
        "music.mp3",
        "music.wav",
    ):
        cand = audio_dir / name
        if cand.exists() and cand.is_file():
            return cand
    return None


def _plan_av_review_timestamps(
    total_s: float,
    seam_times: list[float],
    *,
    start_s: float | None = None,
    duration_s: float | None = None,
    sample_fps: float | None = None,
    sample_count: int | None = None,
    max_frames: int = 16,
) -> tuple[list[float], float, float, str, float]:
    """Plan Agentic 2-tier AV Review timestamps: Tier 1 broad scan or Tier 2 adaptive window zoom (<=16 frames)."""
    safe_total = max(0.5, float(total_s or 0.5))
    cap = max(3, min(16, int(sample_count or max_frames)))
    is_zoom = any(v is not None for v in (start_s, duration_s, sample_fps))
    if not is_zoom:
        n_auto = max(8, min(cap, int(round(safe_total / 3.0)))) if sample_count is None else cap
        if safe_total <= 16.0 and sample_count is None:
            n_auto = max(4, min(cap, int(round(safe_total))))
        raw_pts = [round(safe_total * (i + 0.5) / n_auto, 2) for i in range(n_auto)]
        nudged = _nudge_settled_timestamps(raw_pts, seam_times, safe_total)
        eff_fps = round(len(nudged) / safe_total, 2)
        return nudged, 0.0, round(safe_total, 2), "broad_scan", eff_fps

    w_start = max(0.0, min(safe_total - 0.15, float(start_s or 0.0)))
    req_fps = max(0.25, min(6.0, float(sample_fps or 1.0)))
    default_dur = min(safe_total - w_start, max(1.0, cap / req_fps))
    w_dur = min(safe_total - w_start, max(0.5, float(duration_s if duration_s is not None else default_dur)))
    w_end = min(safe_total, w_start + w_dur)
    raw_n = max(2, int(round(w_dur * req_fps)))
    n_frames = min(cap, raw_n)
    step = w_dur / float(n_frames)
    pts = [round(min(safe_total - 0.03, w_start + (i + 0.5) * step), 2) for i in range(n_frames)]
    eff_fps = round(n_frames / max(0.2, w_dur), 2)
    return pts, round(w_start, 2), round(w_end, 2), "window_zoom", eff_fps


def _analyze_audio_per_second(audio_path: Path, total_s: float) -> dict[str, Any]:
    """Fast 16kHz mono PCM DSP scan of 100% of the audio track (per-second RMS, peak, harshness, silence, mini-waveform)."""
    import math

    import numpy as np

    sr = 16000
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(audio_path),
            "-ac",
            "1",
            "-ar",
            str(sr),
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        timeout=30,
        check=True,
    )
    pcm = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if pcm.size == 0:
        return {"source": audio_path.name, "duration_s": 0.0, "per_second": [], "flagged_seconds": []}

    dur_audio = pcm.size / float(sr)
    n_secs = max(1, int(math.ceil(max(dur_audio, float(total_s or 0.0)))))
    per_sec: list[dict[str, Any]] = []
    silent_run = 0
    for sec in range(n_secs):
        i0 = sec * sr
        i1 = min(pcm.size, (sec + 1) * sr)
        if i0 >= pcm.size:
            seg = np.zeros(sr // 4, dtype=np.float32)
        else:
            seg = pcm[i0:i1]
        rms = float(np.sqrt(np.mean(seg * seg)) + 1e-9)
        peak = float(np.max(np.abs(seg)) + 1e-9)
        rms_db = round(max(-80.0, 20.0 * math.log10(rms)), 1)
        peak_dbfs = round(max(-80.0, 20.0 * math.log10(peak)), 1)
        # First-difference energy ratio approximates high-frequency harshness/sibilance/white-noise energy.
        if seg.size > 4:
            diff = np.diff(seg)
            hf_ratio = round(float(np.mean(diff * diff) / (np.mean(seg * seg) + 1e-9)) / 4.0, 3)
        else:
            hf_ratio = 0.0
        is_sil = rms_db < -42.0
        silent_run = (silent_run + 1) if is_sil else 0
        flags: list[str] = []
        if peak_dbfs >= -0.5:
            flags.append("clipping")
        if is_sil and silent_run >= 2 and sec < max(1, int(dur_audio) - 1):
            flags.append("dead_air")
        if hf_ratio > 0.45 and rms_db > -28.0:
            flags.append("harsh_high_freq")
        # 8 mini-waveform bars for visual rendering under each frame cell
        bars: list[float] = []
        sub_len = max(1, seg.size // 8)
        for bi in range(8):
            chunk = seg[bi * sub_len : (bi + 1) * sub_len] if bi * sub_len < seg.size else seg[-1:]
            b_rms = float(np.sqrt(np.mean(chunk * chunk)) + 1e-9)
            b_db = max(-55.0, min(0.0, 20.0 * math.log10(b_rms)))
            bars.append(round((b_db + 55.0) / 55.0, 3))
        per_sec.append(
            {
                "sec": sec,
                "rms_db": rms_db,
                "peak_dbfs": peak_dbfs,
                "hf_ratio": hf_ratio,
                "is_silence": is_sil,
                "flags": flags,
                "wave_bars": bars,
            }
        )
    flagged = [
        {"sec": row["sec"], "rms_db": row["rms_db"], "peak_dbfs": row["peak_dbfs"], "flags": row["flags"]}
        for row in per_sec
        if row["flags"]
    ]
    return {
        "source": audio_path.name,
        "duration_s": round(dur_audio, 2),
        "per_second": per_sec,
        "flagged_seconds": flagged[:20],
    }


def _extract_window_mp3(
    audio_path: Path,
    out_mp3: Path,
    start_s: float,
    duration_s: float,
    max_bytes: int = 148_000,
) -> tuple[Path, bytes] | None:
    """Encode a compact mono MP3 window (24k -> 16k fallback) guaranteed <= 148 KB for MCP AudioContent."""
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    dur_clamped = max(1.0, min(48.0, float(duration_s or 15.0)))
    for bitrate in ("24k", "16k"):
        cmd = [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, start_s):.3f}",
            "-t",
            f"{dur_clamped:.3f}",
            "-i",
            str(audio_path),
            "-ac",
            "1",
            "-ar",
            "22050",
            "-b:a",
            bitrate,
            str(out_mp3),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
        if proc.returncode == 0 and out_mp3.exists():
            raw = out_mp3.read_bytes()
            if len(raw) <= max_bytes:
                return out_mp3, raw
    return None


def _compose_av_review_board(
    frame_paths: list[Path],
    labels: list[str],
    sublabels: list[str],
    audio_bins: list[dict[str, Any] | None],
    out_jpg: Path,
) -> tuple[Path, str]:
    """Render an unobstructed AV Review board with per-frame timestamp, dB badge, 8-bar mini-waveform & spoken text."""
    from PIL import Image, ImageDraw

    if not frame_paths:
        raise ValueError("No frames to compose av_review board.")
    n = len(frame_paths)
    cols = 5 if n in (5, 10, 15) else (4 if n >= 4 else n)
    tile_w = 248 if cols >= 5 else 290
    header_h = 22
    wave_h = 24
    sub_h = 22
    font_ui, has_uni_ui = _load_unicode_pill_font(12)
    font_sm, _ = _load_unicode_pill_font(11)

    tiles: list[Any] = []
    for idx, fpath in enumerate(frame_paths):
        im = Image.open(fpath).convert("RGB")
        tw, th = im.size
        scale = tile_w / float(max(1, tw))
        new_h = max(120, int(round(th * scale)))
        im = im.resize((tile_w, new_h), Image.Resampling.LANCZOS)

        cell = Image.new("RGB", (tile_w, header_h + new_h + wave_h + sub_h), (11, 17, 32))
        cell.paste(im, (0, header_h))
        draw = ImageDraw.Draw(cell)

        lbl = labels[idx] if idx < len(labels) else f"#{idx}"
        ab = audio_bins[idx] if idx < len(audio_bins) else None
        # Top bar: timestamp + audio dB badge
        draw.rectangle([0, 0, tile_w, header_h], fill=(15, 23, 42))
        draw.text((6, 4), lbl[:20], fill=(226, 232, 240), font=font_sm)
        if isinstance(ab, dict):
            rms_db = ab.get("rms_db", -80.0)
            flags = ab.get("flags") or []
            if "clipping" in flags or "harsh_high_freq" in flags:
                badge_col = (239, 68, 68)
                badge_txt = f"CLIP {rms_db:.0f}dB" if "clipping" in flags else f"HARSH {rms_db:.0f}dB"
            elif "dead_air" in flags or ab.get("is_silence"):
                badge_col = (245, 158, 11)
                badge_txt = f"SIL {rms_db:.0f}dB"
            else:
                badge_col = (34, 197, 94)
                badge_txt = f"{rms_db:.0f}dB"
            bw = min(96, max(44, len(badge_txt) * 6 + 10))
            draw.rectangle([tile_w - bw - 4, 2, tile_w - 4, header_h - 3], fill=badge_col)
            draw.text((tile_w - bw, 4), badge_txt[:14], fill=(10, 14, 24), font=font_sm)

        # Mini-waveform strip directly below the frame
        wy0 = header_h + new_h
        draw.rectangle([0, wy0, tile_w, wy0 + wave_h], fill=(8, 13, 25))
        bars = ab.get("wave_bars") if isinstance(ab, dict) and isinstance(ab.get("wave_bars"), list) else []
        if bars:
            n_bars = len(bars)
            pad_x = 6
            bar_slot = (tile_w - pad_x * 2) / float(max(1, n_bars))
            for bi, amp in enumerate(bars):
                a_clamped = max(0.06, min(1.0, float(amp or 0.0)))
                bh = max(2, int(round(a_clamped * (wave_h - 6))))
                bx0 = int(pad_x + bi * bar_slot + 2)
                bx1 = max(bx0 + 3, int(pad_x + (bi + 1) * bar_slot - 2))
                b_col = (239, 68, 68) if a_clamped > 0.92 else ((56, 189, 248) if a_clamped > 0.28 else (100, 116, 139))
                draw.rectangle([bx0, wy0 + wave_h - 3 - bh, bx1, wy0 + wave_h - 3], fill=b_col)
        else:
            draw.text((6, wy0 + 5), "no audio track yet", fill=(100, 116, 139), font=font_sm)

        # Spoken context line
        sy0 = wy0 + wave_h
        draw.rectangle([0, sy0, tile_w, sy0 + sub_h], fill=(15, 23, 42))
        stxt = (sublabels[idx] if idx < len(sublabels) else "").strip()
        if stxt:
            if not has_uni_ui:
                stxt = _ascii_fold_label(stxt)
            max_chars = max(18, tile_w // 7)
            shown = stxt if len(stxt) <= max_chars else (stxt[: max_chars - 1].rstrip() + "...")
            draw.text((6, sy0 + 4), shown, fill=(248, 250, 252), font=font_ui)

        tiles.append(cell)

    rows = (len(tiles) + cols - 1) // cols
    cell_h = max(t.height for t in tiles)
    gap = 8
    sheet_w = cols * tile_w + gap * (cols + 1)
    sheet_h = rows * cell_h + gap * (rows + 1)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (6, 10, 18))
    for i, t in enumerate(tiles):
        r, c = divmod(i, cols)
        sheet.paste(t, (gap + c * (tile_w + gap), gap + r * (cell_h + gap)))

    raw, b64 = _compress_jpeg_b64(sheet, max_bytes=440_000)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw)
    return out_jpg, b64


def _load_project_visual_context(
    pdir: Path,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    sb_file = pdir / "storyboard.json"
    dt_file = pdir / "design_tokens.json"
    wt_file = pdir / "audio" / "word_timestamps.json"
    beats_file = pdir / "audio" / "beats.json"
    vis_file = pdir / "audio" / "visemes.json"
    sb = json.loads(sb_file.read_text(encoding="utf-8")) if sb_file.exists() else {}
    dt = json.loads(dt_file.read_text(encoding="utf-8")) if dt_file.exists() else {}
    words = (
        json.loads(wt_file.read_text(encoding="utf-8")).get("words", []) if wt_file.exists() else []
    )
    beats = json.loads(beats_file.read_text(encoding="utf-8")) if beats_file.exists() else {}
    visemes = json.loads(vis_file.read_text(encoding="utf-8")) if vis_file.exists() else {}
    return sb, dt, words, beats, visemes


def _project_uses_maplibre(pdir: Path) -> bool:
    """Detect DeterministicMap / maplibre-gl usage so headless Chrome locks concurrency=1 (official Remotion rule)."""
    scenes_dir = pdir / "scenes_src"
    if not scenes_dir.exists():
        return False
    for fp in scenes_dir.rglob("*"):
        if not fp.is_file() or fp.suffix.lower() not in (".ts", ".tsx"):
            continue
        try:
            txt = fp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "DeterministicMap" in txt or "maplibre-gl" in txt:
            return True
    return False


def _comp_id_for_scene(scene_id: str) -> str:
    import re

    return re.sub(r"[^a-zA-Z0-9-]", "-", scene_id)


def _prepare_public_dir(pdir: Path, tmp_dir: Path) -> Path:
    """Copy real assets/* and audio/* (under _audio/) into a local-SSD Remotion publicDir.

    Avoids symlinks into Modal Volume v2 FUSE mounts because @remotion/bundler's copyPublicDir
    uses Dirent isFile()/isDirectory(), which returns false for symlinks and causes 404s.
    """
    pub_dir = tmp_dir / "_public"
    if pub_dir.exists():
        shutil.rmtree(pub_dir, ignore_errors=True)
    pub_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = pdir / "assets"
    if assets_dir.exists():
        for entry in assets_dir.iterdir():
            target = pub_dir / entry.name
            if entry.is_dir():
                shutil.copytree(entry, target, symlinks=False, dirs_exist_ok=True)
            elif entry.is_file():
                shutil.copy2(entry, target)
    audio_dir = pdir / "audio"
    if audio_dir.exists():
        shutil.copytree(audio_dir, pub_dir / "_audio", symlinks=False, dirs_exist_ok=True)
    draco_src = REMOTION_BASE / "node_modules" / "three" / "examples" / "jsm" / "libs" / "draco" / "gltf"
    if not draco_src.exists():
        draco_src = REMOTION_BASE / "node_modules" / "three" / "examples" / "jsm" / "libs" / "draco"
    if draco_src.exists():
        shutil.copytree(draco_src, pub_dir / "_draco", symlinks=False, dirs_exist_ok=True)
    earth_src = Path(BRAIN_MOUNT) / "library" / "earth"
    if earth_src.exists():
        shutil.copytree(earth_src, pub_dir / "_earth", symlinks=False, dirs_exist_ok=True)
    return pub_dir


def _build_atempo_chain(speed: float) -> str:
    """Build chained FFmpeg atempo filters covering 0.25..4.0 safely."""
    s = max(0.25, min(4.0, float(speed or 1.0)))
    parts: list[str] = []
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5")
        s *= 2.0
    parts.append(f"atempo={s:.4f}")
    return ",".join(parts)


def _normalize_clip_audio_entries(scene_obj: dict[str, Any]) -> list[dict[str, Any]]:
    """Accept legacy single clip_audio dict or v9.0 clip_audio[] array inside a Continuous Act."""
    raw = (scene_obj.get("audio") or {}).get("clip_audio")
    if raw is None:
        raw = scene_obj.get("clip_audio")
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
    valid: list[dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        mode = str(entry.get("mode") or "mute").lower()
        if mode in ("ambient", "soundbite"):
            valid.append(entry)
    return valid


def _extract_single_clip_audio(
    pdir: Path,
    ca: dict[str, Any],
    fallback_visual: dict[str, Any],
    default_dur_s: float,
    out_wav: Path,
) -> Path | None:
    asset_rel = str(ca.get("asset_path") or fallback_visual.get("asset_path") or "").strip()
    if not asset_rel:
        return None
    asset_path = Path(asset_rel)
    if not asset_path.is_absolute():
        asset_path = workspace.safe_resolve(pdir, asset_rel)
    if not asset_path.exists() or asset_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".svg"):
        return None
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "csv=p=0",
            str(asset_path),
        ],
        capture_output=True,
        text=True,
    )
    if not probe.stdout.strip():
        return None
    trim_start = max(0.0, float(ca.get("trim_start_s", fallback_visual.get("trim_start_s", 0.0)) or 0.0))
    speed = max(0.25, min(4.0, float(ca.get("speed", fallback_visual.get("speed", 1.0)) or 1.0)))
    l_cut_s = max(0.0, float(ca.get("l_cut_s", 0.0) or 0.0))
    j_cut_s = max(0.0, float(ca.get("j_cut_s", 0.0) or 0.0))
    cue_dur = float(ca.get("duration_s", default_dur_s) or default_dur_s)
    extract_dur = max(0.2, cue_dur + l_cut_s + j_cut_s)
    src_seek = max(0.0, trim_start - j_cut_s)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y"]
    if src_seek > 0.0:
        cmd += ["-ss", f"{src_seek:.3f}"]
    cmd += [
        "-i",
        str(asset_path),
        "-t",
        f"{extract_dur:.3f}",
        "-vn",
        "-af",
        _build_atempo_chain(speed),
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(out_wav),
    ]
    subprocess.run(cmd, capture_output=True, check=True)
    return out_wav


def _extract_scene_clip_audios(pdir: Path, scene_obj: dict[str, Any], dur_s: float) -> list[Path]:
    """Extract synchronized 48kHz clip WAVs for single clip_audio dict or multi-cue clip_audio[] array."""
    sid = str(scene_obj.get("id", "scene_01"))
    raw = (scene_obj.get("audio") or {}).get("clip_audio")
    if raw is None:
        raw = scene_obj.get("clip_audio")
    visual = scene_obj.get("visual") or {}
    entries = _normalize_clip_audio_entries(scene_obj)
    if not entries:
        return []
    out_paths: list[Path] = []
    is_list = isinstance(raw, list)
    for idx, ca in enumerate(entries):
        out_wav = pdir / "audio" / (f"clip_{sid}_{idx:02d}.wav" if is_list else f"clip_{sid}.wav")
        built = _extract_single_clip_audio(pdir, ca, visual, dur_s, out_wav)
        if built is not None:
            out_paths.append(built)
    return out_paths


def _extract_scene_clip_audio(pdir: Path, scene_obj: dict[str, Any], dur_s: float) -> Path | None:
    """Backward-compatible helper returning the first extracted clip audio WAV, if any."""
    paths = _extract_scene_clip_audios(pdir, scene_obj, dur_s)
    return paths[0] if paths else None


def _build_scene_props(
    scene: dict[str, Any],
    design_tokens: dict[str, Any],
    words: list[dict[str, Any]],
    width: int,
    height: int,
    fps: int,
    safe_zone: str,
    beats: dict[str, Any] | None = None,
    visemes: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int]:
    dur_s = max(0.5, float(scene.get("duration_s", 3.0)))
    dur_frames = max(1, int(round(dur_s * fps)))
    visual = scene.get("visual") or {}
    audio = scene.get("audio") or {}
    scene_words = scene.get("words") or words
    props = {
        "width": width,
        "height": height,
        "fps": fps,
        "durationInFrames": dur_frames,
        "design_tokens": design_tokens,
        "beats": beats or {},
        "visemes": visemes or {},
        "scene": {
            "id": str(scene.get("id", "scene_01")),
            "headline": str(
                visual.get("on_screen_text") or audio.get("narration") or "OneAll Studio"
            ),
            "subtext": str(visual.get("subtext") or ""),
            "accentBadge": str(visual.get("badge") or ""),
            "words": scene_words,
            "safeZonePreset": safe_zone,
            "showSafeZoneGuide": False,
        },
    }
    return props, dur_frames


_BUNDLE_CACHE_ROOT = Path("/tmp/oneall_bundle_cache")


def _compute_bundle_cache_digest(pdir: Path, extra_entry: str | None = None) -> str:
    """Deterministic cross-container SHA-256 digest (content-hashed primitives + scenes_src + size-hashed assets)."""
    h = hashlib.sha256()
    h.update(b"v152_bundle|")
    h.update((extra_entry or "").encode("utf-8"))
    prims_d = REMOTION_BASE / "src" / "primitives"
    if prims_d.exists():
        for f in sorted(prims_d.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(prims_d).as_posix()
            try:
                raw = f.read_bytes()
                h.update(f"|prim:{rel}:{len(raw)}:".encode("utf-8"))
                h.update(hashlib.sha256(raw).digest())
            except OSError:
                st = f.stat()
                h.update(f"|prim:{rel}:{st.st_size}:{int(st.st_mtime)}".encode("utf-8"))
    scenes_d = pdir / "scenes_src"
    if scenes_d.exists():
        for f in sorted(scenes_d.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(pdir).as_posix()
            try:
                raw = f.read_bytes()
                h.update(f"|{rel}:{len(raw)}:".encode("utf-8"))
                h.update(hashlib.sha256(raw).digest())
            except OSError:
                st = f.stat()
                h.update(f"|{rel}:{st.st_size}:{int(st.st_mtime)}".encode("utf-8"))
    assets_d = pdir / "assets"
    if assets_d.exists():
        for f in sorted(assets_d.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(pdir).as_posix()
            st = f.stat()
            h.update(f"|{rel}:{st.st_size}".encode("utf-8"))
    return h.hexdigest()[:20]


def _load_shared_bundle_to_local(pdir: Path, shared_bundle_rel: str) -> str | None:
    """Copy a pre-built Volume bundle onto fast container-local SSD (reusing if already local)."""
    rel = str(shared_bundle_rel or "").strip().lstrip("/")
    if not rel:
        return None
    src_dir = pdir / rel
    if not (src_dir / "index.html").exists():
        return None
    digest_name = src_dir.name
    local_dir = _BUNDLE_CACHE_ROOT / f"shared_{pdir.name}_{digest_name}"
    if (local_dir / "index.html").exists():
        try:
            local_dir.touch()
        except Exception:
            pass
        return str(local_dir)
    _BUNDLE_CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    staging = _BUNDLE_CACHE_ROOT / f"_copy_{pdir.name}_{digest_name}_{int(time.time() * 1000)}"
    try:
        shutil.copytree(src_dir, staging, symlinks=False, dirs_exist_ok=True)
        if local_dir.exists():
            shutil.rmtree(staging, ignore_errors=True)
        else:
            staging.rename(local_dir)
        return str(local_dir)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        return None


def _get_or_build_project_bundle(
    pdir: Path,
    tmp_dir: Path,
    extra_entry: str | None = None,
    timeout_s: int = 120,
    persist_to_volume: bool = True,
) -> tuple[str, bool]:
    """Reuse local SSD OR Volume-persisted Webpack bundle by SHA-256 across preview & render workers."""
    digest = _compute_bundle_cache_digest(pdir, extra_entry=extra_entry)
    cache_dir = _BUNDLE_CACHE_ROOT / digest
    vol_cache_root = pdir / ".bundle_cache"
    vol_bundle_dir = vol_cache_root / digest

    if (cache_dir / "index.html").exists():
        try:
            cache_dir.touch()
        except Exception:
            pass
        if persist_to_volume and not extra_entry and not (vol_bundle_dir / "index.html").exists():
            try:
                vol_cache_root.mkdir(parents=True, exist_ok=True)
                for old_d in vol_cache_root.iterdir():
                    if old_d.is_dir() and old_d.name != digest:
                        shutil.rmtree(old_d, ignore_errors=True)
                shutil.copytree(cache_dir, vol_bundle_dir, symlinks=False, dirs_exist_ok=True)
            except Exception:
                pass
        return str(cache_dir), True

    if not extra_entry and (vol_bundle_dir / "index.html").exists():
        _BUNDLE_CACHE_ROOT.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(vol_bundle_dir, cache_dir, symlinks=False, dirs_exist_ok=True)
            if (cache_dir / "index.html").exists():
                return str(cache_dir), True
        except Exception:
            shutil.rmtree(cache_dir, ignore_errors=True)

    _BUNDLE_CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    existing = sorted(
        (d for d in _BUNDLE_CACHE_ROOT.iterdir() if d.is_dir()),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    for stale in existing[2:]:
        shutil.rmtree(stale, ignore_errors=True)

    pub_dir = _prepare_public_dir(pdir, tmp_dir)
    scenes_dir = pdir / "scenes_src"
    cmd = [
        "bundle-project",
        "--scenes-dir",
        str(scenes_dir),
        "--public-dir",
        str(pub_dir),
        "--out-dir",
        str(cache_dir),
    ]
    if extra_entry:
        cmd += ["--extra-entry", extra_entry]
    res = _run_node_helper(cmd, timeout_s=timeout_s)
    serve_url = str(res.get("serve_url") or cache_dir)

    if persist_to_volume and not extra_entry and (Path(serve_url) / "index.html").exists():
        try:
            vol_cache_root.mkdir(parents=True, exist_ok=True)
            for old_d in vol_cache_root.iterdir():
                if old_d.is_dir() and old_d.name != digest:
                    shutil.rmtree(old_d, ignore_errors=True)
            shutil.copytree(serve_url, vol_bundle_dir, symlinks=False, dirs_exist_ok=True)
        except Exception:
            pass
    return serve_url, False


def _build_safe_zone_probe_cfg(safe_zone: str, *, has_captions: bool = True) -> dict[str, int]:
    sz = SAFE_ZONES.get(safe_zone, SAFE_ZONES["universal_9x16"])
    cap_top = 0
    if has_captions and (safe_zone.endswith("9x16") or safe_zone == "portrait_4x5"):
        cap_top = int(sz["height"] - sz["bottom"] - 185)
    return {
        "left": int(sz["left"]),
        "top": int(sz["top"]),
        "right": int(sz["right"]),
        "bottom": int(sz["bottom"]),
        "captionTop": cap_top,
    }


def _run_preflight_v2_checks(pdir: Path) -> dict[str, Any]:
    """Pure technical static checks (v13.0) complementing tsc --noEmit: staticFile, atWord & duration (zero artistic regexes)."""
    scenes_dir = pdir / "scenes_src"
    assets_dir = pdir / "assets"
    audio_dir = pdir / "audio"
    asset_errors: list[str] = []
    cue_warnings: list[str] = []
    duration_warnings: list[str] = []

    static_re = re.compile(r"""staticFile\(\s*(['"])([^'"$]+)\1\s*\)""")
    atword_re = re.compile(r"""atWord(?:InRange)?\(\s*(['"])([^'"]+)\1""")
    atword_seg_re = re.compile(r"""atWordInSeg\(\s*(\d+)\s*,\s*(['"])([^'"]+)\2""")

    wt_words: list[dict[str, Any]] = []
    wt_file = audio_dir / "word_timestamps.json"
    if wt_file.exists():
        try:
            wt_raw = json.loads(wt_file.read_text(encoding="utf-8"))
            if isinstance(wt_raw, dict):
                wt_words = [w for w in (wt_raw.get("words") or []) if isinstance(w, dict)]
        except Exception:
            wt_words = []

    seen_assets: set[str] = set()
    seen_words: set[str] = set()
    sync_ref_re = re.compile(
        r"\b(?:atWord|atWordInSeg|atWordInRange|CUE_WORDS|CUE_BEATS_S|CUE_DROPS_S|CUE_SEGMENTS|CUES\.|cueFrame|cueProgress|cueActive|BEATS\.|beatProgress|stepProgress|useGlobalFrame|useSegmentClock)\b"
    )
    sync_refs_count = 0
    if scenes_dir.exists():
        for src_file in sorted(scenes_dir.rglob("*")):
            if src_file.suffix.lower() not in (".ts", ".tsx"):
                continue
            if src_file.name in ("_cues.ts", "_assets.ts", "_score.ts"):
                continue
            text = src_file.read_text(encoding="utf-8", errors="replace")
            sync_refs_count += len(sync_ref_re.findall(text))
            rel_src = src_file.relative_to(scenes_dir).as_posix()
            for _q, lit in static_re.findall(text):
                clean = lit.replace("\\", "/").lstrip("/")
                if not clean or clean in seen_assets or clean.startswith("_draco/"):
                    continue
                seen_assets.add(clean)
                if clean.startswith("_audio/"):
                    target = audio_dir / clean[len("_audio/") :]
                elif clean.startswith("_earth/"):
                    rel_earth = clean[len("_earth/") :]
                    brain_earth = Path(BRAIN_MOUNT) / "library" / "earth" / rel_earth
                    seed_earth = Path(__file__).resolve().parents[2] / "studio_seed" / "library" / "earth" / rel_earth
                    target = brain_earth if brain_earth.exists() else seed_earth
                else:
                    target = assets_dir / clean
                if not target.exists():
                    asset_errors.append(f"{rel_src}: staticFile('{lit}') not found on disk.")
            if wt_words:
                for _q, needle in atword_re.findall(text):
                    if not needle or needle in seen_words:
                        continue
                    seen_words.add(needle)
                    if choreography._match_word_phrase(wt_words, needle, 0) is None:
                        cue_warnings.append(f"{rel_src}: atWord('{needle}') did not match word_timestamps.json.")
                for seg_s, _q, needle in atword_seg_re.findall(text):
                    key_s = f"{seg_s}:{needle}"
                    if not needle or key_s in seen_words:
                        continue
                    seen_words.add(key_s)
                    if choreography._match_word_phrase(wt_words, needle, 0) is None:
                        cue_warnings.append(f"{rel_src}: atWordInSeg({seg_s}, '{needle}') did not match word_timestamps.json.")

    sb_file = pdir / "storyboard.json"
    if sb_file.exists():
        try:
            sb = json.loads(sb_file.read_text(encoding="utf-8"))
            video_dur = sum(
                max(0.0, float(s.get("duration_s", 0.0) or 0.0))
                for s in (sb.get("scenes") or [])
                if isinstance(s, dict)
            )
            voice_dur = 0.0
            if wt_words:
                voice_dur = max(float(w.get("end", 0.0) or 0.0) for w in wt_words)
            seg_file = audio_dir / "segments_meta.json"
            if seg_file.exists():
                seg_raw = json.loads(seg_file.read_text(encoding="utf-8"))
                segs = seg_raw if isinstance(seg_raw, list) else (seg_raw.get("segments") or [])
                if segs:
                    voice_dur = max(
                        voice_dur,
                        max(float(s.get("end_s", s.get("end", 0.0)) or 0.0) for s in segs if isinstance(s, dict)),
                    )
            if voice_dur > 0.0 and video_dur > 0.0 and video_dur < (voice_dur - 0.3):
                duration_warnings.append(
                    f"Video duration ({video_dur:.2f}s) is shorter than voice track ({voice_dur:.2f}s) by {voice_dur - video_dur:.2f}s."
                )
        except Exception:
            pass

    has_beats_json = False
    beats_file = audio_dir / "beats.json"
    if beats_file.exists():
        try:
            braw = json.loads(beats_file.read_text(encoding="utf-8"))
            has_beats_json = isinstance(braw, dict) and bool(braw.get("beats"))
        except Exception:
            has_beats_json = False

    sync_advisory = ""
    if (wt_words or has_beats_json) and sync_refs_count == 0:
        sync_advisory = (
            "Audio clock exists (_cues.ts/_score.ts) with 0 visual sync refs in scenes_src/ — "
            "bind key reveals to useGlobalFrame() + atWord()/CUES/CUE_BEATS_S for 0ms audio-visual lock."
        )

    from modal_studio.engines import qc_gate as _qc_mod

    caption_preview = _qc_mod.preview_caption_pages(wt_words) if wt_words else {"page_count": 0, "max_cps": 0.0, "pages": []}

    return {
        "asset_errors": asset_errors[:20],
        "cue_warnings": cue_warnings[:15],
        "duration_warnings": duration_warnings[:5],
        "sync_refs_count": sync_refs_count,
        "sync_advisory": sync_advisory,
        "caption_pages_preview": caption_preview,
    }


def visual_preflight(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    scenes_dir = pdir / "scenes_src"
    res = _run_node_helper(["preflight", "--scenes-dir", str(scenes_dir)], timeout_s=120)
    v2 = _run_preflight_v2_checks(pdir)
    all_ok = bool(res.get("ok")) and len(v2["asset_errors"]) == 0
    skill_hint = ""
    if not all_ok:
        skill_path = Path(BRAIN_MOUNT) / "skills" / "oneall-studio" / "SKILL.md"
        if skill_path.exists():
            skill_hint = skill_path.read_text(encoding="utf-8")[:600]
    sync_note = f" [advisory: {v2['sync_advisory']}]" if v2.get("sync_advisory") else ""
    return {
        "ok": all_ok,
        "status": "done",
        "summary": (
            f"Preflight ok={all_ok} ({len(res.get('errors', []))} TS errors, "
            f"{len(v2['asset_errors'])} asset errors, {len(v2['cue_warnings'])} cue warnings, "
            f"{len(v2['duration_warnings'])} duration warnings, {v2.get('sync_refs_count', 0)} sync refs).{sync_note}"
        ),
        "estimated_cost_usd": estimate_cost_usd(1.0, 2.0, time.monotonic() - t0),
        "data": {**res, **v2, **({"skill_hint": skill_hint} if skill_hint else {})},
    }


def _is_safe_public_http_url(raw_url: str) -> tuple[bool, str]:
    """Validate public http/https URL and block localhost/private/link-local IPs (SSRF protection)."""
    return net_safety.is_safe_public_http_url(raw_url)


def visual_capture_webpage(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    """Capture crisp 2x PNG screenshot of a public webpage via Playwright with optional focus_text pixel bbox."""
    from PIL import Image

    from modal_studio.engines import asset_passport

    t0 = time.monotonic()
    raw_url = str(args.get("url") or "").strip()
    if not raw_url:
        return {
            "ok": False,
            "status": "failed",
            "error_code": "MISSING_URL",
            "summary": "capture_webpage requires a public `url`.",
        }
    safe_ok, safe_err = _is_safe_public_http_url(raw_url)
    if not safe_ok:
        return {
            "ok": False,
            "status": "failed",
            "error_code": "UNSAFE_URL",
            "summary": safe_err,
        }

    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    assets_dir = pdir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    raw_name = str(args.get("filename") or "").strip()
    if not raw_name:
        from urllib.parse import urlparse

        slug = re.sub(r"[^a-zA-Z0-9_-]", "_", (urlparse(raw_url).hostname or "webpage"))[:28].strip("_") or "webpage"
        raw_name = f"web_{slug}.png"
    if not raw_name.lower().endswith(".png"):
        raw_name = f"{Path(raw_name).stem}.png"
    out_png = workspace.safe_resolve(assets_dir, raw_name)

    viewport_mode = str(args.get("viewport") or "desktop").lower()
    if viewport_mode not in ("desktop", "mobile"):
        viewport_mode = "desktop"
    full_page = bool(args.get("full_page", False))
    focus_text = str(args.get("focus_text") or "").strip()
    raw_focus_texts = args.get("focus_texts")
    focus_texts: list[str] = []
    if isinstance(raw_focus_texts, list):
        focus_texts = [str(x).strip() for x in raw_focus_texts if str(x or "").strip()][:6]
    hide_overlays = bool(args.get("hide_overlays", True))

    cmd = [
        "capture-webpage",
        "--url",
        raw_url,
        "--out-png",
        str(out_png),
        "--viewport",
        viewport_mode,
        "--dpr",
        "2",
        "--full-page",
        "true" if full_page else "false",
        "--hide-overlays",
        "true" if hide_overlays else "false",
    ]
    if focus_text:
        cmd += ["--focus-text", focus_text]
    if focus_texts:
        cmd += ["--focus-texts", json.dumps(focus_texts, ensure_ascii=False)]

    res = _run_node_helper(cmd, timeout_s=60)
    if not res.get("ok") or not out_png.exists():
        reason = res.get("block_reason") or "capture_failed"
        return {
            "ok": False,
            "status": "failed",
            "error_code": "WEBPAGE_BLOCKED" if res.get("blocked") else "CAPTURE_FAILED",
            "summary": (
                f"Webpage blocked by {reason} ({res.get('final_url') or raw_url}). "
                "Do not bypass; pick an alternative public source or render an editorial quote card."
            ),
            "estimated_cost_usd": estimate_cost_usd(1.0, 2.0, time.monotonic() - t0),
            "worker_duration_s": round(time.monotonic() - t0, 2),
            "data": res,
        }

    # Update Asset Passport + scenes_src/_assets.ts
    passport_entry = asset_passport.inspect_asset_passport(out_png, pdir, asset_kind="image")
    if res.get("focus_bbox"):
        passport_entry["focus_bbox"] = res["focus_bbox"]
    if isinstance(res.get("focus_bboxes"), dict) and res["focus_bboxes"]:
        passport_entry["focus_bboxes"] = res["focus_bboxes"]
    asset_passport.update_asset_manifest_and_ts(pdir, passport_entry)

    # Compact JPEG preview for multimodal inspection
    im = Image.open(out_png).convert("RGB")
    img_w, img_h = im.size
    prev_im = im.copy()
    prev_im.thumbnail((1080, 1440), Image.Resampling.LANCZOS)
    _, prev_b64 = _compress_jpeg_b64(prev_im, max_bytes=420_000)
    qc_dir = pdir / "qc_reports"
    qc_dir.mkdir(exist_ok=True)
    prev_jpg = qc_dir / f"{out_png.stem}_preview.jpg"
    prev_jpg.write_bytes(base64.b64decode(prev_b64))
    media_entry: dict[str, Any] = {
        "inline_base64": prev_b64,
        "mime_type": "image/jpeg",
        "label": out_png.stem,
    }
    try:
        r2_key = f"outputs/{project_id}/qc/{prev_jpg.name}"
        upload_file(r2_key, prev_jpg, "image/jpeg")
        media_entry["r2_key"] = r2_key
    except Exception:
        pass

    return {
        "ok": True,
        "status": "done",
        "summary": (
            f"Captured `{out_png.name}` ({img_w}x{img_h}, viewport={viewport_mode}, "
            f"focus_matched={res.get('focus_matched')}) -> updated scenes_src/_assets.ts."
        ),
        "estimated_cost_usd": estimate_cost_usd(1.0, 2.0, time.monotonic() - t0),
        "worker_duration_s": round(time.monotonic() - t0, 2),
        "data": {
            "rel_path": f"assets/{out_png.name}",
            "static_path": out_png.name,
            "width": img_w,
            "height": img_h,
            "http_status": res.get("http_status"),
            "final_url": res.get("final_url"),
            "title": res.get("title"),
            "focus_text": res.get("focus_text"),
            "focus_texts": res.get("focus_texts"),
            "focus_matched": res.get("focus_matched"),
            "focus_bbox": res.get("focus_bbox"),
            "focus_bboxes": res.get("focus_bboxes"),
            "hide_overlays": res.get("hide_overlays"),
            "possible_paywall": res.get("possible_paywall"),
        },
        "media": [media_entry],
    }



def visual_preview_frames(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    sb, dt, words, beats, visemes = _load_project_visual_context(pdir)
    scenes = [s for s in (sb.get("scenes") or []) if isinstance(s, dict)]
    mode = str(args.get("mode", "av_review"))
    include_xray = bool(args.get("include_xray", False))
    enable_dom_audit = bool(args.get("dom_audit", mode == "av_review"))
    target_file = str(args.get("target_file") or "").strip()
    from modal_studio.config import (
        infer_aspect_from_storyboard,
        infer_default_profile_and_safe_zone,
    )

    aspect = infer_aspect_from_storyboard(sb)
    fps = int(sb.get("fps", 30))
    res_key = str(args.get("resolution", "540p"))
    _, safe_zone = infer_default_profile_and_safe_zone(sb, safe_zone=args.get("platform_safe_zone"))
    grid_size = str(args.get("grid_size", "4x4"))
    anchor_grid = bool(args.get("anchor_grid", False))
    out_w, out_h = visual_utils.resolve_dimensions(res_key, aspect)
    logical_w, logical_h, scale = visual_utils.resolve_logical_and_scale(res_key, aspect)
    sz_probe = _build_safe_zone_probe_cfg(safe_zone, has_captions=bool(words))
    bundle_cache_hit = False
    qc_dir = pdir / "qc_reports"
    qc_dir.mkdir(parents=True, exist_ok=True)

    # Clean unobstructed Look-Dev preview (works on _models/*.tsx even before storyboard.json exists!).
    if mode == "lookdev":
        tmp_dir = Path(tempfile.mkdtemp(prefix=f"oneall_ld_{pdir.name}_"))
        try:
            scenes_dir = pdir / "scenes_src"
            frame_paths: list[Path] = []
            labels: list[str] = []
            dom_reports_ld: list[dict[str, Any] | None] = []
            if target_file:
                resolved_target = workspace.safe_resolve(scenes_dir, target_file)
                if not resolved_target.exists() or resolved_target.suffix.lower() != ".tsx":
                    return {
                        "ok": False,
                        "status": "failed",
                        "error_code": "LOOKDEV_TARGET_MISSING",
                        "summary": f"Look-dev target not found or not .tsx inside scenes_src/: `{target_file}`.",
                    }
                rel_posix = resolved_target.relative_to(scenes_dir).as_posix()
                serve_url, bundle_cache_hit = _get_or_build_project_bundle(pdir, tmp_dir, extra_entry=rel_posix)
                raw_frames = args.get("lookdev_frames")
                matched_dur_f = 120
                for sc_item in scenes:
                    if str(sc_item.get("id") or "") == resolved_target.stem:
                        matched_dur_f = max(
                            120, int(round(max(0.5, float(sc_item.get("duration_s", 4.0))) * fps))
                        )
                        break
                if isinstance(raw_frames, list) and raw_frames:
                    ld_frames = [max(0, int(f)) for f in raw_frames[:3]]
                    ld_dur_frames = max(matched_dur_f, max(ld_frames) + 1)
                else:
                    ld_frames = [15, 60, 105]
                    ld_dur_frames = max(120, matched_dur_f)
                props: dict[str, Any] = {
                    "width": logical_w,
                    "height": logical_h,
                    "fps": fps,
                    "durationInFrames": ld_dur_frames,
                    "design_tokens": dt,
                    "beats": beats,
                    "visemes": visemes,
                    "scene": {"id": resolved_target.stem, "safeZonePreset": safe_zone, "showSafeZoneGuide": False},
                }
                if enable_dom_audit:
                    props["__oneallDomAudit"] = True
                    props["__oneallSafeZone"] = sz_probe
                pf = tmp_dir / "lookdev.json"
                pf.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
                sd = tmp_dir / "ld_out"
                stills_args = [
                    "stills",
                    "--serve-url",
                    serve_url,
                    "--composition",
                    "LookDevTarget",
                    "--props-file",
                    str(pf),
                    "--out-dir",
                    str(sd),
                    "--frames",
                    ",".join(map(str, ld_frames)),
                ]
                if abs(scale - 1.0) > 1e-3:
                    stills_args += ["--scale", str(scale)]
                out = _run_node_helper(stills_args, timeout_s=180)
                audits_map = out.get("dom_audits") if isinstance(out.get("dom_audits"), dict) else {}
                frame_paths = [Path(p) for p in out["outputs"]]
                labels = [f"{resolved_target.stem} f{f}" for f in ld_frames]
                dom_reports_ld = [audits_map.get(str(f)) for f in ld_frames]
                out_name = f"lookdev_{resolved_target.stem}.jpg"
            else:
                if not scenes:
                    return {
                        "ok": False,
                        "status": "failed",
                        "summary": "Pass `target_file` (e.g. '_models/Hero.tsx') or define storyboard.scenes for mode='lookdev'.",
                    }
                serve_url, bundle_cache_hit = _get_or_build_project_bundle(pdir, tmp_dir)
                for scene_obj in scenes[:3]:
                    sid_obj = str(scene_obj.get("id", "scene_01"))
                    comp_id = _comp_id_for_scene(sid_obj) if (scenes_dir / f"{sid_obj}.tsx").exists() else "StudioScene"
                    props, dur_f = _build_scene_props(scene_obj, dt, words, logical_w, logical_h, fps, safe_zone, beats, visemes)
                    if enable_dom_audit:
                        props["__oneallDomAudit"] = True
                        props["__oneallSafeZone"] = sz_probe
                    pf = tmp_dir / f"ld_{sid_obj}.json"
                    pf.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
                    target_f = max(0, min(dur_f - 1, int(round(dur_f * 0.5))))
                    sd = tmp_dir / f"ld_{sid_obj}"
                    stills_args = [
                        "stills",
                        "--serve-url",
                        serve_url,
                        "--composition",
                        comp_id,
                        "--props-file",
                        str(pf),
                        "--out-dir",
                        str(sd),
                        "--frames",
                        str(target_f),
                    ]
                    if abs(scale - 1.0) > 1e-3:
                        stills_args += ["--scale", str(scale)]
                    out = _run_node_helper(stills_args, timeout_s=180)
                    audits_map = out.get("dom_audits") if isinstance(out.get("dom_audits"), dict) else {}
                    frame_paths.append(Path(out["outputs"][0]))
                    labels.append(sid_obj)
                    dom_reports_ld.append(audits_map.get(str(target_f)))
                out_name = "lookdev_styleframes.jpg"
            out_jpg = qc_dir / out_name
            _, b64 = _compose_clean_lookdev(frame_paths, labels, out_jpg)
            media_ld: list[dict[str, Any]] = [
                {
                    "inline_base64": b64,
                    "mime_type": "image/jpeg",
                    "label": out_jpg.stem,
                }
            ]
            try:
                r2_key = f"outputs/{project_id}/qc/{out_name}"
                upload_file(r2_key, out_jpg, "image/jpeg")
                media_ld[0]["r2_key"] = r2_key
            except Exception:
                pass
            xray_summary_ld: dict[str, Any] | None = None
            try:
                xray_batch = director_xray.analyze_frames_batch(
                    frame_paths,
                    labels,
                    design_tokens=dt,
                    safe_zone=safe_zone,
                    grid_size=grid_size,
                    return_maps=include_xray,
                )
                if not xray_batch.get("skipped"):
                    xray_summary_ld = xray_batch.get("summary")
                    if include_xray:
                        xray_name = f"xray_{out_name}"
                        xray_jpg = qc_dir / xray_name
                        _, xb64 = director_xray.render_xray_overlay_strip(
                            frame_paths, labels, xray_batch, xray_jpg
                        )
                        xentry: dict[str, Any] = {
                            "inline_base64": xb64,
                            "mime_type": "image/jpeg",
                            "label": xray_jpg.stem,
                        }
                        try:
                            xr2 = f"outputs/{project_id}/qc/{xray_name}"
                            upload_file(xr2, xray_jpg, "image/jpeg")
                            xentry["r2_key"] = xr2
                        except Exception:
                            pass
                        media_ld.append(xentry)
            except Exception:
                xray_summary_ld = None
            data_ld: dict[str, Any] = {
                "mode": "lookdev",
                "target_file": target_file or None,
                "resolution": f"{out_w}x{out_h}",
                "bytes": out_jpg.stat().st_size,
                "frames": labels,
                "bundle_cache_hit": bundle_cache_hit,
            }
            if xray_summary_ld is not None:
                data_ld["director_xray"] = xray_summary_ld
            if enable_dom_audit and any(dom_reports_ld):
                try:
                    data_ld["dom_audit"] = director_xray.evaluate_dom_audit_with_pixels(
                        frame_paths, labels, dom_reports_ld, safe_zone=safe_zone
                    )
                except Exception:
                    pass
            return {
                "ok": True,
                "status": "done",
                "summary": f"Rendered clean Look-Dev preview ({len(frame_paths)} frame(s), no grid/Safe Zone){' + X-Ray heatmap' if include_xray and len(media_ld) > 1 else ''}.",
                "estimated_cost_usd": estimate_cost_usd(1.5, 3.0, time.monotonic() - t0),
                "worker_duration_s": round(time.monotonic() - t0, 2),
                "next_step_hint": "Inspect silhouette, lighting, shadows, and X-Ray focus/clutter; refine _models/*.tsx if needed before timeline assembly.",
                "data": data_ld,
                "media": media_ld,
            }
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    if not scenes:
        return {"ok": False, "status": "failed", "summary": "storyboard.scenes is empty."}

    requested_ids = set(args.get("scene_ids") or [])
    if requested_ids:
        scenes = [s for s in scenes if str(s.get("id")) in requested_ids] or scenes[:1]

    media: list[dict[str, Any]] = []
    strips_meta: list[dict[str, Any]] = []

    if mode not in ("av_review", "motion_burst"):
        mode = "av_review"

    if mode == "av_review":
        tmp_dir = Path(tempfile.mkdtemp(prefix=f"oneall_av_{pdir.name}_"))
        try:
            scenes_dir = pdir / "scenes_src"
            serve_url, bundle_cache_hit = _get_or_build_project_bundle(pdir, tmp_dir)
            spans_av: list[tuple[dict[str, Any], float, float]] = []
            cursor_av = 0.0
            for s_obj in scenes:
                d_s = max(0.5, float(s_obj.get("duration_s", 3.0) or 3.0))
                spans_av.append((s_obj, cursor_av, cursor_av + d_s))
                cursor_av += d_s
            total_av_s = max(0.5, cursor_av)
            seam_times_av = _collect_transition_seams(pdir, total_av_s, fps=fps)

            raw_start = args.get("start_s")
            raw_dur = args.get("duration_s")
            raw_sfps = args.get("sample_fps")
            raw_sc = args.get("sample_count")
            include_audio = bool(args.get("include_audio", False))

            av_times, win_start, win_end, tier_mode, eff_fps = _plan_av_review_timestamps(
                total_av_s,
                seam_times_av,
                start_s=float(raw_start) if raw_start is not None else None,
                duration_s=float(raw_dur) if raw_dur is not None else None,
                sample_fps=float(raw_sfps) if raw_sfps is not None else None,
                sample_count=int(raw_sc) if raw_sc is not None else None,
                max_frames=16,
            )

            # Group frames by scene -> single Chromium browser session per touched scene!
            grouped_av: dict[str, tuple[dict[str, Any], list[tuple[int, float, int]]]] = {}
            for req_idx, t_sec in enumerate(av_times):
                chosen = spans_av[-1]
                for sp in spans_av:
                    if sp[1] <= t_sec < sp[2]:
                        chosen = sp
                        break
                s_obj, s0, s1 = chosen
                sid_obj = str(s_obj.get("id", "scene_01"))
                dur_f = max(1, int(round((s1 - s0) * fps)))
                local_f = max(0, min(dur_f - 1, int(round((t_sec - s0) * fps))))
                grouped_av.setdefault(sid_obj, (s_obj, []))[1].append((req_idx, t_sec, local_f))

            ordered_av: dict[int, tuple[Path, str, dict[str, Any] | None]] = {}
            for sid_obj, (s_obj, reqs) in grouped_av.items():
                comp_id = _comp_id_for_scene(sid_obj) if (scenes_dir / f"{sid_obj}.tsx").exists() else "StudioScene"
                props, _ = _build_scene_props(s_obj, dt, words, logical_w, logical_h, fps, safe_zone, beats, visemes)
                if enable_dom_audit:
                    props["__oneallDomAudit"] = True
                    props["__oneallSafeZone"] = sz_probe
                pf = tmp_dir / f"av_{sid_obj}.json"
                pf.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
                unique_frames = sorted({r[2] for r in reqs})
                sd = tmp_dir / f"av_{sid_obj}"
                stills_args = [
                    "stills",
                    "--serve-url",
                    serve_url,
                    "--composition",
                    comp_id,
                    "--props-file",
                    str(pf),
                    "--out-dir",
                    str(sd),
                    "--frames",
                    ",".join(map(str, unique_frames)),
                ]
                if abs(scale - 1.0) > 1e-3:
                    stills_args += ["--scale", str(scale)]
                out = _run_node_helper(stills_args, timeout_s=210)
                audits_av = out.get("dom_audits") if isinstance(out.get("dom_audits"), dict) else {}
                f_map = {uf: Path(out_p) for uf, out_p in zip(unique_frames, out["outputs"], strict=False)}
                for req_idx, t_sec, local_f in reqs:
                    mm, ss = divmod(t_sec, 60.0)
                    ordered_av[req_idx] = (
                        f_map[local_f],
                        f"{int(mm):02d}:{ss:04.1f} · f{local_f}",
                        audits_av.get(str(local_f)),
                    )

            av_paths = [ordered_av[i][0] for i in sorted(ordered_av)]
            av_labels = [ordered_av[i][1] for i in sorted(ordered_av)]
            av_dom_reports = [ordered_av[i][2] for i in sorted(ordered_av)]
            av_spoken = [_spoken_context_at(words, t_s) for t_s in av_times]

            # Full-timeline per-second audio DSP scan on Radio Cut audio/master_mix.wav (or dialogue fallback)
            audio_src = _resolve_av_review_audio_source(pdir)
            audio_dsp: dict[str, Any] | None = None
            audio_bins: list[dict[str, Any] | None] = [None] * len(av_times)
            if audio_src is not None:
                try:
                    audio_dsp = _analyze_audio_per_second(audio_src, total_av_s)
                    sec_rows = audio_dsp.get("per_second") or []
                    if sec_rows:
                        for i_t, t_sec in enumerate(av_times):
                            sec_idx = max(0, min(len(sec_rows) - 1, int(t_sec)))
                            audio_bins[i_t] = sec_rows[sec_idx]
                except Exception:
                    audio_dsp = None

            out_av_jpg = qc_dir / "av_review.jpg"
            _, b64_av = _compose_av_review_board(av_paths, av_labels, av_spoken, audio_bins, out_av_jpg)
            entry_av: dict[str, Any] = {
                "inline_base64": b64_av,
                "mime_type": "image/jpeg",
                "label": "av_review",
            }
            try:
                r2_av = f"outputs/{project_id}/qc/av_review.jpg"
                upload_file(r2_av, out_av_jpg, "image/jpeg")
                entry_av["r2_key"] = r2_av
            except Exception:
                pass
            media.append(entry_av)

            # Extract synced window MP3 (always upload to R2 for human playback; inline AudioContent ONLY if include_audio=True)
            mp3_r2_key: str | None = None
            mp3_bytes_len = 0
            if audio_src is not None:
                win_mp3_dur = min(45.0, max(1.0, win_end - win_start))
                mp3_res = _extract_window_mp3(audio_src, qc_dir / "av_review_window.mp3", win_start, win_mp3_dur)
                if mp3_res is not None:
                    mp3_path, mp3_raw = mp3_res
                    mp3_bytes_len = len(mp3_raw)
                    audio_entry: dict[str, Any] = {
                        "mime_type": "audio/mpeg",
                        "label": f"av_audio_{int(win_start)}s_{int(win_end)}s",
                    }
                    try:
                        mp3_r2_key = f"outputs/{project_id}/qc/av_review_window.mp3"
                        upload_file(mp3_r2_key, mp3_path, "audio/mpeg")
                        audio_entry["r2_key"] = mp3_r2_key
                    except Exception:
                        mp3_r2_key = None
                    if include_audio:
                        audio_entry["inline_base64"] = base64.b64encode(mp3_raw).decode("ascii")
                    if audio_entry.get("r2_key") or audio_entry.get("inline_base64"):
                        media.append(audio_entry)

            # Consecutive frame motion deltas (catch static stretches or flash spikes)
            visual_flags: list[dict[str, Any]] = []
            for pi in range(1, len(av_paths)):
                delta = _mean_rgb_delta(av_paths[pi - 1], av_paths[pi])
                if delta < 2.5:
                    visual_flags.append({"time_s": av_times[pi], "flag": "static_frame", "rgb_delta": delta})
                elif delta > 65.0:
                    visual_flags.append({"time_s": av_times[pi], "flag": "sharp_cut_or_flash", "rgb_delta": delta})

            av_meta: dict[str, Any] = {
                "mode": "av_review",
                "tier_mode": tier_mode,
                "window_s": [win_start, win_end],
                "effective_fps": eff_fps,
                "frames_count": len(av_paths),
                "timestamps_s": av_times,
                "total_duration_s": round(total_av_s, 2),
                "audio_source": audio_src.name if audio_src is not None else None,
                "audio_window_mp3_bytes": mp3_bytes_len,
                "include_audio_inline": bool(include_audio and mp3_bytes_len > 0),
                "audio_flagged_seconds": (audio_dsp or {}).get("flagged_seconds") or [],
                "visual_flags": visual_flags[:12],
                "bytes": out_av_jpg.stat().st_size,
            }
            if enable_dom_audit and any(av_dom_reports):
                try:
                    av_meta["dom_audit"] = director_xray.evaluate_dom_audit_with_pixels(
                        av_paths, av_labels, av_dom_reports, safe_zone=safe_zone
                    )
                except Exception:
                    pass
            try:
                xray_av = director_xray.analyze_frames_batch(
                    av_paths,
                    av_labels,
                    design_tokens=dt,
                    safe_zone=safe_zone,
                    grid_size=grid_size,
                    return_maps=include_xray,
                )
                if not xray_av.get("skipped"):
                    av_meta["director_xray"] = xray_av.get("summary")
            except Exception:
                pass
            strips_meta.append(av_meta)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    elif mode == "motion_burst":
        tmp_dir = Path(tempfile.mkdtemp(prefix=f"oneall_mb_{pdir.name}_"))
        try:
            scenes_dir = pdir / "scenes_src"
            serve_url, bundle_cache_hit = _get_or_build_project_bundle(pdir, tmp_dir)
            spans_mb: list[tuple[dict[str, Any], float, float]] = []
            cursor = 0.0
            for s_obj in scenes:
                d_s = max(0.5, float(s_obj.get("duration_s", 3.0) or 3.0))
                spans_mb.append((s_obj, cursor, cursor + d_s))
                cursor += d_s
            total_s = max(0.5, cursor)
            seam_times_mb = _collect_transition_seams(pdir, total_s)

            raw_start = args.get("timestamp_s")
            if raw_start is None and isinstance(args.get("timestamps_s"), list) and args["timestamps_s"]:
                raw_start = args["timestamps_s"][0]
            start_sec = max(0.0, min(total_s - 0.1, float(raw_start if raw_start is not None else total_s * 0.25)))
            n_frames = max(4, min(12, int(args.get("sample_count", 8) or 8)))
            step_f = max(1, min(15, int(args.get("step_frames", 4) or 4)))

            burst_times: list[float] = []
            for k in range(n_frames):
                t_k = min(total_s - 0.03, start_sec + (k * step_f) / fps)
                burst_times.append(round(t_k, 3))

            grouped_mb: dict[str, tuple[dict[str, Any], list[tuple[int, float, int]]]] = {}
            for req_idx, t_sec in enumerate(burst_times):
                chosen = spans_mb[-1]
                for sp in spans_mb:
                    if sp[1] <= t_sec < sp[2]:
                        chosen = sp
                        break
                s_obj, s_start, s_end = chosen
                sid_obj = str(s_obj.get("id", "scene_01"))
                dur_f = max(1, int(round((s_end - s_start) * fps)))
                local_f = max(0, min(dur_f - 1, int(round((t_sec - s_start) * fps))))
                grouped_mb.setdefault(sid_obj, (s_obj, []))[1].append((req_idx, t_sec, local_f))

            ordered_mb: dict[int, tuple[Path, str, int, bool]] = {}
            for sid_obj, (s_obj, reqs) in grouped_mb.items():
                comp_id = _comp_id_for_scene(sid_obj) if (scenes_dir / f"{sid_obj}.tsx").exists() else "StudioScene"
                props, _ = _build_scene_props(s_obj, dt, words, logical_w, logical_h, fps, safe_zone, beats, visemes)
                pf = tmp_dir / f"mb_{sid_obj}.json"
                pf.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
                unique_frames = sorted({r[2] for r in reqs})
                sd = tmp_dir / f"mb_{sid_obj}"
                stills_args = [
                    "stills",
                    "--serve-url",
                    serve_url,
                    "--composition",
                    comp_id,
                    "--props-file",
                    str(pf),
                    "--out-dir",
                    str(sd),
                    "--frames",
                    ",".join(map(str, unique_frames)),
                ]
                if abs(scale - 1.0) > 1e-3:
                    stills_args += ["--scale", str(scale)]
                out = _run_node_helper(stills_args, timeout_s=180)
                f_map = {uf: Path(out_p) for uf, out_p in zip(unique_frames, out["outputs"], strict=False)}
                for req_idx, t_sec, local_f in reqs:
                    in_tr = any(abs(t_sec - sm) <= 0.25 for sm in seam_times_mb)
                    tag = " [TR]" if in_tr else ""
                    ordered_mb[req_idx] = (f_map[local_f], f"{t_sec:.2f}s · f{local_f}{tag}", local_f, in_tr)

            frame_paths = [ordered_mb[i][0] for i in sorted(ordered_mb)]
            labels = [ordered_mb[i][1] for i in sorted(ordered_mb)]
            frame_indices = [ordered_mb[i][2] for i in sorted(ordered_mb)]
            in_tr_flags = [ordered_mb[i][3] for i in sorted(ordered_mb)]
            spoken_list = [_spoken_context_at(words, t_sec) for t_sec in burst_times]
            out_jpg = qc_dir / "motion_burst.jpg"
            _, b64 = _compose_overview_board(frame_paths, labels, out_jpg, sublabels=spoken_list)
            entry_mb: dict[str, Any] = {
                "inline_base64": b64,
                "mime_type": "image/jpeg",
                "label": "motion_burst",
            }
            try:
                r2_mb = f"outputs/{project_id}/qc/motion_burst.jpg"
                upload_file(r2_mb, out_jpg, "image/jpeg")
                entry_mb["r2_key"] = r2_mb
            except Exception:
                pass
            media.append(entry_mb)
            strips_meta.append(
                {
                    "mode": "motion_burst",
                    "start_s": round(start_sec, 3),
                    "step_frames": step_f,
                    "samples": len(frame_paths),
                    "timestamps_s": burst_times,
                    "frame_indices": frame_indices,
                    "in_transition_flags": in_tr_flags,
                    "bytes": out_jpg.stat().st_size,
                }
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    grid_note = f"with {grid_size} grid ({safe_zone})" if anchor_grid else "clean unobstructed"
    return {
        "ok": True,
        "status": "done",
        "summary": f"Rendered {len(media)} {mode} preview(s) at {out_w}x{out_h} (logical {logical_w}x{logical_h}, scale={scale}, {grid_note}).",
        "estimated_cost_usd": estimate_cost_usd(1.5, 3.0, time.monotonic() - t0),
        "worker_duration_s": round(time.monotonic() - t0, 2),
        "next_step_hint": "Review visuals against script.md; fix any issues with patch_text/batch_write, then render_scenes.",
        "data": {
            "mode": mode,
            "resolution": f"{out_w}x{out_h}",
            "logical_resolution": f"{logical_w}x{logical_h}",
            "scale": scale,
            "grid_size": grid_size,
            "safe_zone": safe_zone,
            "bundle_cache_hit": bundle_cache_hit,
            "strips": strips_meta,
        },
        "media": media,
    }


def _render_chunk_impl(
    project_id: str,
    scene_obj: dict[str, Any],
    design_tokens: dict[str, Any],
    words: list[dict[str, Any]],
    beats: dict[str, Any],
    visemes: dict[str, Any],
    w: int,
    h: int,
    fps: int,
    safe_zone: str,
    start_frame: int,
    end_frame: int,
    out_ts_path: str,
    scale: float = 1.0,
    shared_bundle_rel: str = "",
) -> dict[str, Any]:
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"oneall_chunk_{pdir.name}_"))
    try:
        sid = str(scene_obj.get("id", "scene_01"))
        scenes_dir = pdir / "scenes_src"
        serve_url = _load_shared_bundle_to_local(pdir, shared_bundle_rel)
        if not serve_url:
            serve_url, _ = _get_or_build_project_bundle(pdir, tmp_dir, persist_to_volume=False)
        comp_id = _comp_id_for_scene(sid) if (scenes_dir / f"{sid}.tsx").exists() else "StudioScene"
        props, _ = _build_scene_props(scene_obj, design_tokens, words, w, h, fps, safe_zone, beats, visemes)
        pf = tmp_dir / f"{sid}.json"
        pf.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
        out_ts = Path(out_ts_path)
        out_ts.parent.mkdir(parents=True, exist_ok=True)
        chunk_timeout_s = 1500
        chunk_concurrency = "1" if _project_uses_maplibre(pdir) else "auto"
        render_args = [
            "render",
            "--serve-url",
            serve_url,
            "--composition",
            comp_id,
            "--props-file",
            str(pf),
            "--out-mp4",
            str(out_ts),
            "--codec",
            "h264-ts",
            "--start-frame",
            str(start_frame),
            "--end-frame",
            str(end_frame),
            "--crf",
            "18",
            "--concurrency",
            chunk_concurrency,
            "--timeout-s",
            str(chunk_timeout_s),
        ]
        if abs(scale - 1.0) > 1e-3:
            render_args += ["--scale", str(scale)]
        res = _run_node_helper(render_args, timeout_s=chunk_timeout_s)
        return {
            "ok": True,
            "path": str(out_ts),
            "start_frame": start_frame,
            "end_frame": end_frame,
            "gl": res.get("gl"),
            "duration_ms": res.get("duration_ms"),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def visual_render_oneshot_chunk(
    project_id: str,
    scene_obj: dict[str, Any],
    design_tokens: dict[str, Any],
    words: list[dict[str, Any]],
    beats: dict[str, Any],
    visemes: dict[str, Any],
    w: int,
    h: int,
    fps: int,
    safe_zone: str,
    start_frame: int,
    end_frame: int,
    out_ts_path: str,
    scale: float = 1.0,
    shared_bundle_rel: str = "",
) -> dict[str, Any]:
    return _render_chunk_impl(
        project_id, scene_obj, design_tokens, words, beats, visemes, w, h, fps, safe_zone,
        start_frame, end_frame, out_ts_path, scale=scale,
        shared_bundle_rel=shared_bundle_rel,
    )


def _render_scene_batch_impl(
    project_id: str,
    batch_items: list[dict[str, Any]],
    design_tokens: dict[str, Any],
    words: list[dict[str, Any]],
    resolution: str,
    aspect: str,
    fps: int,
    safe_zone: str,
    engine: str,
    force: bool,
    beats: dict[str, Any] | None = None,
    visemes: dict[str, Any] | None = None,
    shared_bundle_rel: str = "",
) -> list[dict[str, Any]]:
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    cache_dir = pdir / "scenes_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"oneall_batch_{pdir.name}_"))
    w, h = visual_utils.resolve_dimensions(resolution, aspect)
    logical_w, logical_h, remotion_scale = visual_utils.resolve_logical_and_scale(resolution, aspect)

    scenes_dir = pdir / "scenes_src"
    project_serve_url: str | None = _load_shared_bundle_to_local(pdir, shared_bundle_rel)
    results: list[dict[str, Any]] = []
    concurrency = "auto"

    try:
        for item in batch_items:
            sid = str(item["id"])
            scene_hash = str(item["scene_hash"])
            item_engine = str(item.get("engine") or engine or "remotion")
            out_mp4 = cache_dir / f"{sid}_{scene_hash}.mp4"
            if out_mp4.exists() and out_mp4.stat().st_size > 1024 and not force:
                results.append(
                    {
                        "scene_id": sid,
                        "hash": scene_hash,
                        "engine": item_engine,
                        "cache_hit": True,
                        "path": str(out_mp4),
                    }
                )
                continue

            for old in cache_dir.glob(f"{sid}_*.mp4"):
                old.unlink(missing_ok=True)

            scene_obj = item["scene"]
            visual = scene_obj.get("visual") or {}
            dur_s = max(0.5, float(scene_obj.get("duration_s", 3.0)))

            # Synchronize real clip original audio (ambient/soundbite) for BOTH ffmpeg & remotion scenes.
            clip_wav = _extract_scene_clip_audio(pdir, scene_obj, dur_s)

            if item_engine == "playwright":
                html_file = scenes_dir / f"{sid}.html"
                html_url = str(visual.get("html_url") or "").strip()
                pw_args = [
                    "playwright",
                    "--out-mp4",
                    str(out_mp4),
                    "--width",
                    str(w),
                    "--height",
                    str(h),
                    "--fps",
                    str(fps),
                    "--duration-s",
                    str(dur_s),
                ]
                if html_file.exists():
                    pw_args += ["--html-file", str(html_file)]
                elif html_url:
                    pw_args += ["--url", html_url]
                else:
                    raise RuntimeError(
                        f"Playwright scene `{sid}` missing scenes_src/{sid}.html and visual.html_url."
                    )
                out = _run_node_helper(pw_args, timeout_s=240)
                results.append(
                    {
                        "scene_id": sid,
                        "hash": scene_hash,
                        "engine": "playwright",
                        "cache_hit": False,
                        "path": str(out_mp4),
                        "size_bytes": out_mp4.stat().st_size,
                        "duration_ms": out.get("duration_ms"),
                    }
                )
                continue

            if item_engine == "ffmpeg":
                asset_rel = str(visual.get("asset_path") or "").strip()
                asset_path = Path(asset_rel) if asset_rel else None
                if asset_path is not None and not asset_path.is_absolute():
                    asset_path = workspace.safe_resolve(pdir, asset_rel)
                if asset_path is None or not asset_path.exists():
                    raise RuntimeError(f"FFmpeg scene `{sid}` missing visual.asset_path.")
                fit = str(visual.get("fit") or "cover").lower()
                trim_start_s = max(0.0, float(visual.get("trim_start_s", 0.0) or 0.0))
                speed = max(0.25, min(4.0, float(visual.get("speed", 1.0) or 1.0)))
                ken_burns = str(visual.get("ken_burns") or "").strip().lower()
                chromakey = visual.get("chromakey")
                is_image = asset_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                total_frames = max(1, int(round(dur_s * fps)))

                vf_parts: list[str] = []
                if is_image and ken_burns in ("zoom_in", "zoom_out", "pan_left", "pan_right"):
                    if ken_burns == "zoom_in":
                        z_expr, x_expr, y_expr = "min(zoom+0.0015,1.18)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
                    elif ken_burns == "zoom_out":
                        z_expr, x_expr, y_expr = "if(lte(zoom,1.0),1.18,max(1.0,zoom-0.0015))", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
                    elif ken_burns == "pan_left":
                        z_expr, x_expr, y_expr = "1.12", f"(iw-iw/zoom)*(1-on/{total_frames})", "ih/2-(ih/zoom/2)"
                    else:
                        z_expr, x_expr, y_expr = "1.12", f"(iw-iw/zoom)*(on/{total_frames})", "ih/2-(ih/zoom/2)"
                    vf_parts.append(
                        f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
                        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={total_frames}:s={w}x{h}:fps={fps}"
                    )
                else:
                    if not is_image and abs(speed - 1.0) > 0.01:
                        vf_parts.append(f"setpts=PTS/{speed:.4f}")
                    if isinstance(chromakey, dict) and chromakey.get("color"):
                        ck_col = str(chromakey.get("color", "0x00ff00"))
                        ck_sim = float(chromakey.get("similarity", 0.25))
                        ck_blend = float(chromakey.get("blend", 0.08))
                        vf_parts.append(f"chromakey={ck_col}:{ck_sim:.2f}:{ck_blend:.2f}")
                    vf_parts.append(
                        f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
                        if fit == "contain"
                        else f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
                    )
                vf_parts.append("format=yuv420p")

                in_args: list[str] = []
                if is_image:
                    in_args = ["-loop", "1", "-i", str(asset_path)]
                else:
                    if trim_start_s > 0.0:
                        in_args += ["-ss", f"{trim_start_s:.3f}"]
                    in_args += ["-i", str(asset_path)]
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        *in_args,
                        "-t",
                        f"{dur_s:.3f}",
                        "-vf",
                        ",".join(vf_parts),
                        "-r",
                        str(fps),
                        "-c:v",
                        "libx264",
                        "-crf",
                        "20",
                        "-an",
                        "-movflags",
                        "+faststart",
                        str(out_mp4),
                    ],
                    capture_output=True,
                    check=True,
                )
                results.append(
                    {
                        "scene_id": sid,
                        "hash": scene_hash,
                        "engine": "ffmpeg",
                        "fit": fit,
                        "trim_start_s": trim_start_s,
                        "speed": speed,
                        "ken_burns": ken_burns or None,
                        "clip_audio_wav": str(clip_wav) if clip_wav else None,
                        "cache_hit": False,
                        "path": str(out_mp4),
                        "size_bytes": out_mp4.stat().st_size,
                    }
                )
                continue

            # Single Webpack bundle per container (or reused pre-built shared bundle) for ALL scenes in this batch!
            if project_serve_url is None:
                project_serve_url, _ = _get_or_build_project_bundle(pdir, tmp_dir, persist_to_volume=False)

            has_custom_tsx = (scenes_dir / f"{sid}.tsx").exists()
            comp_id = _comp_id_for_scene(sid) if has_custom_tsx else "StudioScene"
            props, _ = _build_scene_props(
                scene_obj, design_tokens, words, logical_w, logical_h, fps, safe_zone, beats, visemes
            )
            pf = tmp_dir / f"{sid}.json"
            pf.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
            effective_concurrency = "1" if _project_uses_maplibre(pdir) else concurrency
            render_args = [
                "render",
                "--serve-url",
                project_serve_url,
                "--composition",
                comp_id,
                "--props-file",
                str(pf),
                "--out-mp4",
                str(out_mp4),
                "--crf",
                "16",
                "--concurrency",
                effective_concurrency,
            ]
            if abs(remotion_scale - 1.0) > 1e-3:
                render_args += ["--scale", str(remotion_scale)]
            out = _run_node_helper(render_args, timeout_s=240)
            results.append(
                {
                    "scene_id": sid,
                    "hash": scene_hash,
                    "engine": "remotion",
                    "custom_tsx": has_custom_tsx,
                    "gl": out.get("gl"),
                    "clip_audio_wav": str(clip_wav) if clip_wav else None,
                    "cache_hit": False,
                    "path": str(out_mp4),
                    "size_bytes": out_mp4.stat().st_size,
                    "duration_ms": out.get("duration_ms"),
                }
            )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return results


def visual_render_scene_batch(
    project_id: str,
    batch_items: list[dict[str, Any]],
    design_tokens: dict[str, Any],
    words: list[dict[str, Any]],
    resolution: str,
    aspect: str,
    fps: int,
    safe_zone: str,
    engine: str,
    force: bool,
    beats: dict[str, Any] | None = None,
    visemes: dict[str, Any] | None = None,
    shared_bundle_rel: str = "",
) -> list[dict[str, Any]]:
    return _render_scene_batch_impl(
        project_id, batch_items, design_tokens, words, resolution, aspect, fps, safe_zone, engine, force, beats, visemes,
        shared_bundle_rel=shared_bundle_rel,
    )


def _run_chunks_fail_fast(chunk_fn: Any, arg_rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    """Run render chunks cleanly (GitHub Actions Matrix fans out across runners at CLI level)."""
    return [chunk_fn(*row) for row in arg_rows]

def visual_render_scenes(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    sb, dt, words, beats, visemes = _load_project_visual_context(pdir)
    scenes = [s for s in (sb.get("scenes") or []) if isinstance(s, dict)]
    if not scenes:
        return {"ok": False, "status": "failed", "summary": "storyboard.scenes is empty."}

    req_ids = args.get("scene_ids", "all")
    if isinstance(req_ids, list) and req_ids:
        target_set = set(map(str, req_ids))
        scenes = [s for s in scenes if str(s.get("id")) in target_set]

    resolution = str(args.get("resolution", "draft_480p"))
    engine = str(args.get("engine", "remotion"))
    from modal_studio.config import (
        infer_aspect_from_storyboard,
        infer_default_profile_and_safe_zone,
    )

    force = bool(args.get("force", False))
    aspect = infer_aspect_from_storyboard(sb)
    fps = int(sb.get("fps", 30))
    _, safe_zone = infer_default_profile_and_safe_zone(sb)
    logical_w, logical_h, remotion_scale = visual_utils.resolve_logical_and_scale(resolution, aspect)

    cache_dir = pdir / "scenes_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    normal_cpu_items: list[dict[str, Any]] = []
    oneshot_items: list[dict[str, Any]] = []
    scenes_src = pdir / "scenes_src"
    shared_digest = visual_utils.compute_shared_modules_digest(scenes_src)
    for idx, s in enumerate(scenes, start=1):
        sid = str(s.get("id", f"scene_{idx:02d}"))
        tsx_file = scenes_src / f"{sid}.tsx"
        html_file = scenes_src / f"{sid}.html"
        src_blob = ""
        if tsx_file.exists():
            src_blob += tsx_file.read_text(encoding="utf-8")
        if html_file.exists():
            src_blob += html_file.read_text(encoding="utf-8")
        visual_cfg = s.get("visual") or {}
        scene_engine = str(visual_cfg.get("engine") or engine or "remotion")
        h_val = visual_utils.compute_scene_hash(
            s, dt, src_blob, resolution, scene_engine, shared_digest=shared_digest
        )
        item = {"id": sid, "scene": s, "scene_hash": h_val, "engine": scene_engine}
        dur_s = float(s.get("duration_s", 3.0) or 3.0)
        if False and scene_engine == "remotion" and dur_s > 15.0:
            oneshot_items.append(item)
        else:
            normal_cpu_items.append(item)

    try:
        return _execute_visual_render_scenes_body(
            project_id=project_id,
            pdir=pdir,
            cache_dir=cache_dir,
            dt=dt,
            words=words,
            beats=beats,
            visemes=visemes,
            resolution=resolution,
            aspect=aspect,
            fps=fps,
            safe_zone=safe_zone,
            logical_w=logical_w,
            logical_h=logical_h,
            remotion_scale=remotion_scale,
            engine=engine,
            force=force,
            oneshot_items=oneshot_items,
            normal_cpu_items=normal_cpu_items,
            t0=t0,
        )
    except Exception as exc:
        elapsed_s = max(0.5, time.monotonic() - t0)
        eff_containers = max(
            1,
            visual_utils.compute_oneshot_chunk_count(
                float(oneshot_items[0]["scene"].get("duration_s", 16.0) or 16.0)
            )
            if oneshot_items
            else 1,
        )
        failed_cost = round(
            estimate_cost_usd(2.0, 4.0, elapsed_s) * eff_containers,
            6,
        )
        return {
            "ok": False,
            "status": "failed",
            "summary": f"render_scenes aborted/failed after {elapsed_s:.1f}s (siblings cancelled): {str(exc)[:600]}",
            "estimated_cost_usd": failed_cost,
            "worker_duration_s": round(elapsed_s, 2),
            "next_step_hint": "Inspect the abort reason (watchdog stall/ETA or error), lighten heavy frames, and retry.",
            "data": {
                "containers_cancelled": eff_containers,
                "elapsed_s": round(elapsed_s, 2),
            },
        }


def _execute_visual_render_scenes_body(
    *,
    project_id: str,
    pdir: Path,
    cache_dir: Path,
    dt: dict[str, Any],
    words: list[dict[str, Any]],
    beats: dict[str, Any],
    visemes: dict[str, Any],
    resolution: str,
    aspect: str,
    fps: int,
    safe_zone: str,
    logical_w: int,
    logical_h: int,
    remotion_scale: float,
    engine: str,
    force: bool,
    oneshot_items: list[dict[str, Any]],
    normal_cpu_items: list[dict[str, Any]],
    t0: float,
) -> dict[str, Any]:
    flat: list[dict[str, Any]] = []
    max_parallel_containers = 1

    # Pre-bundle Webpack ONCE on the cheap coordinator (or reuse preview's Volume cache) so 4..8 CPU chunks skip redundant bundling!
    all_remotion_candidates = (
        oneshot_items
        + [x for x in normal_cpu_items if x["engine"] == "remotion"]
    )
    needs_remotion_render = any(
        force or not ((cache_dir / f"{x['id']}_{x['scene_hash']}.mp4").exists() and (cache_dir / f"{x['id']}_{x['scene_hash']}.mp4").stat().st_size > 1024)
        for x in all_remotion_candidates
    )
    shared_bundle_rel = ""
    shared_bundle_cache_hit = False
    if needs_remotion_render:
        coord_tmp = Path(tempfile.mkdtemp(prefix=f"oneall_prebundle_{pdir.name}_"))
        try:
            digest = _compute_bundle_cache_digest(pdir)
            _, shared_bundle_cache_hit = _get_or_build_project_bundle(
                pdir, coord_tmp, persist_to_volume=True
            )
            if (pdir / ".bundle_cache" / digest / "index.html").exists():
                shared_bundle_rel = f".bundle_cache/{digest}"
        except Exception:
            shared_bundle_rel = ""
        finally:
            shutil.rmtree(coord_tmp, ignore_errors=True)

    # 1. Parallel adaptive 4..8-container h264-ts chunking for continuous CPU One-Shot scenes > 15s
    for item in oneshot_items:
        sid = item["id"]
        scene_hash = item["scene_hash"]
        scene_obj = item["scene"]
        out_mp4 = cache_dir / f"{sid}_{scene_hash}.mp4"
        if out_mp4.exists() and out_mp4.stat().st_size > 1024 and not force:
            flat.append({"scene_id": sid, "hash": scene_hash, "engine": "remotion", "cache_hit": True, "path": str(out_mp4), "oneshot_chunked": True})
            continue
        for old in cache_dir.glob(f"{sid}_*.mp4"):
            old.unlink(missing_ok=True)
        dur_s = max(15.1, float(scene_obj.get("duration_s", 16.0)))
        clip_wav = _extract_scene_clip_audio(pdir, scene_obj, dur_s)
        total_frames = max(4, int(round(dur_s * fps)))
        n_chunks = visual_utils.compute_oneshot_chunk_count(dur_s)
        chunk_dir = cache_dir / f"_chunks_{sid}"
        shutil.rmtree(chunk_dir, ignore_errors=True)
        chunk_dir.mkdir(parents=True, exist_ok=True)
        ranges: list[tuple[int, int, str]] = []
        base_len = total_frames // n_chunks
        for c in range(n_chunks):
            f0 = c * base_len
            f1 = (total_frames - 1) if c == n_chunks - 1 else ((c + 1) * base_len - 1)
            ranges.append((f0, f1, str(chunk_dir / f"part_{c:02d}.ts")))
        max_parallel_containers = max(max_parallel_containers, n_chunks)
        chunk_res = _run_chunks_fail_fast(
            visual_render_oneshot_chunk,
            [
                (
                    project_id, scene_obj, dt, words, beats, visemes,
                    logical_w, logical_h, fps, safe_zone,
                    r[0], r[1], r[2], remotion_scale, shared_bundle_rel,
                )
                for r in ranges
            ],
        )
        concat_txt = chunk_dir / "chunks.txt"
        concat_txt.write_text(
            "\n".join(f"file '{Path(cr['path']).as_posix()}'" for cr in chunk_res),
            encoding="utf-8",
        )
        probe_audio = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=index",
                "-of",
                "csv=p=0",
                str(chunk_res[0]["path"]),
            ],
            capture_output=True,
            text=True,
        )
        concat_cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_txt),
            "-c",
            "copy",
        ]
        if probe_audio.stdout.strip():
            concat_cmd += ["-bsf:a", "aac_adtstoasc"]
        concat_cmd += ["-movflags", "+faststart", str(out_mp4)]
        subprocess.run(concat_cmd, capture_output=True, check=True)
        shutil.rmtree(chunk_dir, ignore_errors=True)
        flat.append(
            {
                "scene_id": sid,
                "hash": scene_hash,
                "engine": "remotion",
                "oneshot_chunked": True,
                "chunks": n_chunks,
                "clip_audio_wav": str(clip_wav) if clip_wav else None,
                "cache_hit": False,
                "path": str(out_mp4),
                "size_bytes": out_mp4.stat().st_size,
            }
        )

    # 2. Dispatch CPU batched scenes in parallel.
    if normal_cpu_items:
        batches = visual_utils.build_scene_batches(
            normal_cpu_items, max_containers=8, min_per_batch=1, max_per_batch=2
        )
        batch_results = [
            visual_render_scene_batch(
                project_id, batch, dt, words, resolution, aspect, fps, safe_zone, engine, force, beats, visemes,
                shared_bundle_rel=shared_bundle_rel,
            )
            for batch in batches
        ]
        flat.extend(item for sub in batch_results for item in sub)

    cache_hits = sum(1 for x in flat if x.get("cache_hit"))
    rendered = len(flat) - cache_hits
    return {
        "ok": True,
        "status": "done",
        "summary": f"Processed {len(flat)} scene(s) ({rendered} rendered, {cache_hits} cache hit, {len(oneshot_items)} One-Shot chunked).",
        "estimated_cost_usd": round(
            estimate_cost_usd(2.0, 4.0, time.monotonic() - t0)
            * max(1, max_parallel_containers),
            6,
        ),
        "worker_duration_s": round(time.monotonic() - t0, 2),
        "next_step_hint": "Call assemble_and_master to concatenate scenes, mix audio (music-only safe + clip_audio), and apply Two-Pass loudnorm.",
        "data": {
            "rendered": rendered,
            "cache_hits": cache_hits,
            "oneshot_chunked_count": len(oneshot_items),
            "prebundled_once": bool(shared_bundle_rel),
            "shared_bundle_cache_hit": shared_bundle_cache_hit,
            "scenes": flat,
        },
    }


def _exec_compute_impl(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    pdir.mkdir(parents=True, exist_ok=True)
    command = args.get("command")
    script = args.get("script")
    safe_env = net_safety.build_sanitized_exec_env()
    if script:
        run_path = pdir / "_exec_script.py"
        run_path.write_text(str(script), encoding="utf-8")
        proc = subprocess.run(
            ["python", str(run_path)],
            cwd=str(pdir),
            env=safe_env,
            capture_output=True,
            text=True,
            timeout=180,
        )
    elif command:
        proc = subprocess.run(
            str(command),
            shell=True,
            cwd=str(pdir),
            env=safe_env,
            capture_output=True,
            text=True,
            timeout=180,
        )
    else:
        return {"ok": False, "status": "failed", "summary": "Provide `command` or `script` for visual tier."}
    return {
        "ok": proc.returncode == 0,
        "status": "done" if proc.returncode == 0 else "failed",
        "summary": f"visual exec exit={proc.returncode}",
        "estimated_cost_usd": estimate_cost_usd(2.0, 4.0, time.monotonic() - t0),
        "worker_duration_s": round(time.monotonic() - t0, 2),
        "data": {
            "returncode": proc.returncode,
            "stdout": proc.stdout[-1500:],
            "stderr": proc.stderr[-1500:],
        },
    }


def visual_exec_compute(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    return _exec_compute_impl(project_id, args)


