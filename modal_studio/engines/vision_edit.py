"""Torch-free Phase 2 media, vision, diagram, lip-sync & research engine."""

from __future__ import annotations

import gc
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


def denoise_deepfilternet(in_wav: Path, out_wav: Path) -> dict[str, Any]:
    """Run deep-filter CLI binary (48kHz WAV) with clean Pedalboard fallback."""
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = out_wav.parent / "_df_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_in = tmp_dir / "input_48k.wav"
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(in_wav),
                "-ar",
                "48000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(tmp_in),
            ],
            capture_output=True,
            check=True,
        )
        df_bin = shutil.which("deep-filter")
        if df_bin:
            out_dir = tmp_dir / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            proc = subprocess.run(
                [df_bin, "-o", str(out_dir), "--pf", str(tmp_in)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            candidates = list(out_dir.glob("*.wav"))
            if proc.returncode == 0 and candidates:
                shutil.copy2(candidates[0], out_wav)
                return {"ok": True, "engine": "deep-filter", "path": str(out_wav)}
    except Exception as exc:
        fallback_err = str(exc)
    else:
        fallback_err = "deep-filter unavailable or produced no output"
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    from modal_studio.engines import mastering

    mastering.enhance_dialogue(in_wav, out_wav)
    return {
        "ok": True,
        "engine": "pedalboard_fallback",
        "fallback_reason": fallback_err[:200],
        "path": str(out_wav),
    }


def _probe_duration_and_has_video(media_path: Path) -> tuple[float, bool]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type",
            "-of",
            "json",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(proc.stdout)
    dur = float(info.get("format", {}).get("duration", 0.0) or 0.0)
    has_video = any(s.get("codec_type") == "video" for s in info.get("streams", []))
    return dur, has_video


def cut_silences_smart(
    media_in: Path,
    media_out: Path,
    noise_db: float = -35.0,
    min_silence_s: float = 0.45,
    pad_s: float = 0.08,
) -> dict[str, Any]:
    """Detect and remove dead silences from audio or video using FFmpeg silencedetect."""
    duration, has_video = _probe_duration_and_has_video(media_in)
    detect = subprocess.run(
        [
            "ffmpeg",
            "-nostats",
            "-i",
            str(media_in),
            "-af",
            f"silencedetect=noise={noise_db}dB:d={min_silence_s}",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
    )
    starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9.]+)", detect.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", detect.stderr)]
    silences: list[tuple[float, float]] = []
    for idx, s in enumerate(starts):
        e = ends[idx] if idx < len(ends) else duration
        silences.append((max(0.0, s + pad_s), min(duration, max(0.0, e - pad_s))))

    keeps: list[tuple[float, float]] = []
    cursor = 0.0
    for s, e in silences:
        if s > cursor + 0.05:
            keeps.append((round(cursor, 3), round(s, 3)))
        cursor = max(cursor, e)
    if duration > cursor + 0.05:
        keeps.append((round(cursor, 3), round(duration, 3)))

    media_out.parent.mkdir(parents=True, exist_ok=True)
    if not keeps or (len(keeps) == 1 and keeps[0][0] <= 0.05 and keeps[0][1] >= duration - 0.05):
        shutil.copy2(media_in, media_out)
        return {
            "ok": True,
            "path": str(media_out),
            "original_s": round(duration, 3),
            "trimmed_s": round(duration, 3),
            "segments_kept": 1,
        }

    fc_parts: list[str] = []
    concat_inputs: list[str] = []
    for idx, (s, e) in enumerate(keeps):
        if has_video:
            fc_parts.append(f"[0:v]trim=start={s}:end={e},setpts=PTS-STARTPTS[v{idx}]")
            fc_parts.append(f"[0:a]atrim=start={s}:end={e},asetpts=PTS-STARTPTS[a{idx}]")
            concat_inputs.append(f"[v{idx}][a{idx}]")
        else:
            fc_parts.append(f"[0:a]atrim=start={s}:end={e},asetpts=PTS-STARTPTS[a{idx}]")
            concat_inputs.append(f"[a{idx}]")

    if has_video:
        fc_parts.append(f"{''.join(concat_inputs)}concat=n={len(keeps)}:v=1:a=1[vout][aout]")
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(media_in),
            "-filter_complex",
            ";".join(fc_parts),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(media_out),
        ]
    else:
        fc_parts.append(f"{''.join(concat_inputs)}concat=n={len(keeps)}:v=0:a=1[aout]")
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(media_in),
            "-filter_complex",
            ";".join(fc_parts),
            "-map",
            "[aout]",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(media_out),
        ]
    subprocess.run(cmd, capture_output=True, check=True)
    new_dur, _ = _probe_duration_and_has_video(media_out)
    return {
        "ok": True,
        "path": str(media_out),
        "original_s": round(duration, 3),
        "trimmed_s": round(new_dur, 3),
        "segments_kept": len(keeps),
    }


def auto_reframe_9x16(
    video_in: Path, video_out: Path, target_w: int = 1080, target_h: int = 1920
) -> dict[str, Any]:
    """Reframe landscape/square video to 9:16 with face-tracked EMA smoothing (OpenCV/MediaPipe)."""
    import cv2

    cap = cv2.VideoCapture(str(video_in))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {video_in}")
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    target_aspect = target_w / target_h
    crop_w = min(src_w, int(round(src_h * target_aspect)))
    crop_h = src_h if crop_w < src_w else int(round(src_w / target_aspect))

    face_detector = None
    backend = "center_crop"
    try:
        import mediapipe as mp  # type: ignore[import-not-found]

        if hasattr(mp, "solutions") and hasattr(mp.solutions, "face_detection"):
            face_detector = mp.solutions.face_detection.FaceDetection(
                model_selection=0, min_detection_confidence=0.5
            )
            backend = "mediapipe"
    except Exception:
        face_detector = None

    haar = None
    if face_detector is None:
        cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        if cascade_path.exists():
            haar = cv2.CascadeClassifier(str(cascade_path))
            backend = "opencv_haar"

    smooth_cx = src_w / 2.0
    centers: list[float] = []
    idx = 0
    step = max(1, int(round(fps / 4.0)))
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        if idx % step == 0:
            detected_cx: float | None = None
            if face_detector is not None:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                res = face_detector.process(rgb)
                if res.detections:
                    bb = res.detections[0].location_data.relative_bounding_box
                    detected_cx = (bb.xmin + bb.width / 2.0) * src_w
            elif haar is not None:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                faces = haar.detectMultiScale(gray, scaleFactor=1.2, minNeighbors=4)
                if len(faces) > 0:
                    x, _y, w, _h = max(faces, key=lambda b: b[2] * b[3])
                    detected_cx = x + w / 2.0
            if detected_cx is not None:
                smooth_cx = 0.25 * detected_cx + 0.75 * smooth_cx
                centers.append(smooth_cx)
        idx += 1
    cap.release()
    if face_detector is not None:
        face_detector.close()

    avg_cx = (sum(centers) / len(centers)) if centers else (src_w / 2.0)
    x0 = int(max(0, min(src_w - crop_w, round(avg_cx - crop_w / 2.0))))
    y0 = int(max(0, min(src_h - crop_h, (src_h - crop_h) // 2)))

    video_out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(video_in),
            "-vf",
            f"crop={crop_w}:{crop_h}:{x0}:{y0},scale={target_w}:{target_h},format=yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-c:a",
            "copy",
            str(video_out),
        ],
        capture_output=True,
        check=True,
    )
    return {
        "ok": True,
        "backend": backend if centers else "center_crop",
        "detections": len(centers),
        "crop": {"x": x0, "y": y0, "w": crop_w, "h": crop_h},
        "path": str(video_out),
    }


def remove_bg_birefnet(image_in: Path, image_out: Path, cache_dir: Path) -> dict[str, Any]:
    """Remove background with rembg (birefnet-general-lite -> isnet-general-use -> u2net)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ["U2NET_HOME"] = str(cache_dir)
    import onnxruntime as ort
    from rembg import new_session, remove

    sess_opts = ort.SessionOptions()
    sess_opts.enable_cpu_mem_arena = False
    sess_opts.intra_op_num_threads = 2

    raw = image_in.read_bytes()
    session = None
    model_used = ""
    last_err = ""
    for candidate in ("birefnet-general-lite", "isnet-general-use", "u2net"):
        try:
            session = new_session(
                model_name=candidate,
                sess_opts=sess_opts,
                providers=["CPUExecutionProvider"],
            )
            model_used = candidate
            break
        except Exception as exc:
            last_err = str(exc)
            continue
    if session is None:
        raise RuntimeError(f"rembg failed to load any CPU model: {last_err[:200]}")
    try:
        out_bytes = remove(raw, session=session)
    finally:
        del session
        gc.collect()
    image_out.parent.mkdir(parents=True, exist_ok=True)
    image_out.write_bytes(out_bytes)
    return {"ok": True, "model": model_used, "path": str(image_out)}


def depth_map_3d(image_in: Path, image_out: Path, cache_dir: Path) -> dict[str, Any]:
    """Generate 8-bit grayscale depth map using Depth-Anything-V2-Small ONNX (CPU)."""
    import numpy as np
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download
    from PIL import Image

    cache_dir.mkdir(parents=True, exist_ok=True)
    model_file = None
    for candidate in ("onnx/model_quantized.onnx", "onnx/model.onnx"):
        try:
            model_file = hf_hub_download(
                repo_id="onnx-community/depth-anything-v2-small",
                filename=candidate,
                cache_dir=str(cache_dir),
            )
            break
        except Exception:
            continue
    if model_file is None:
        raise RuntimeError("Could not download Depth-Anything-V2-Small ONNX model.")

    img = Image.open(image_in).convert("RGB")
    orig_w, orig_h = img.size
    resized = np.asarray(img.resize((518, 518), Image.BILINEAR), dtype=np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    tensor = ((resized - mean) / std).transpose(2, 0, 1)[None, ...]

    sess_opts = ort.SessionOptions()
    sess_opts.enable_cpu_mem_arena = False
    sess_opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(
        model_file, sess_options=sess_opts, providers=["CPUExecutionProvider"]
    )
    try:
        input_name = sess.get_inputs()[0].name
        depth = np.asarray(sess.run(None, {input_name: tensor})[0]).squeeze()
    finally:
        del sess
        gc.collect()
    d_min, d_max = float(depth.min()), float(depth.max())
    norm = ((depth - d_min) / max(d_max - d_min, 1e-6) * 255.0).clip(0, 255).astype(np.uint8)
    out_img = Image.fromarray(norm, mode="L").resize((orig_w, orig_h), Image.BILINEAR)
    image_out.parent.mkdir(parents=True, exist_ok=True)
    out_img.save(image_out, format="PNG")
    return {"ok": True, "model": Path(model_file).name, "path": str(image_out)}


def vectorize_svg(image_in: Path, svg_out: Path) -> dict[str, Any]:
    """Trace raster image to clean vector SVG via vtracer (supports 1.x and 0.6.x APIs)."""
    import vtracer

    svg_out.parent.mkdir(parents=True, exist_ok=True)
    if hasattr(vtracer, "convert_image_to_svg"):
        vtracer.convert_image_to_svg(
            str(image_in),
            str(svg_out),
            colormode="color",
            hierarchical="stacked",
            mode="spline",
        )
    elif hasattr(vtracer, "convert_file"):
        vtracer.convert_file(str(image_in), str(svg_out))
    else:
        vtracer.convert_image_to_svg_py(
            str(image_in),
            str(svg_out),
            colormode="color",
            hierarchical="stacked",
            mode="spline",
        )
    return {"ok": True, "size_bytes": svg_out.stat().st_size, "path": str(svg_out)}


def render_d2_diagram(d2_source_or_path: str | Path, svg_out: Path) -> dict[str, Any]:
    """Render D2 diagram text or .d2 file to SVG using the pre-baked d2 binary."""
    d2_bin = shutil.which("d2")
    if not d2_bin:
        raise RuntimeError("`d2` binary not installed in studio-media image.")
    svg_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_d2: Path | None = None
    src_path = Path(str(d2_source_or_path))
    if not (
        isinstance(d2_source_or_path, Path)
        or (len(str(d2_source_or_path)) < 260 and src_path.exists())
    ):
        tmp_d2 = svg_out.with_suffix(".tmp.d2")
        tmp_d2.write_text(str(d2_source_or_path), encoding="utf-8")
        src_path = tmp_d2
    try:
        proc = subprocess.run(
            [d2_bin, str(src_path), str(svg_out)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"d2 failed: {proc.stderr[-400:]}")
    finally:
        if tmp_d2 is not None:
            tmp_d2.unlink(missing_ok=True)
    return {"ok": True, "size_bytes": svg_out.stat().st_size, "path": str(svg_out)}


def generate_lip_sync_visemes(wav_path: Path, out_json: Path) -> dict[str, Any]:
    """Generate phonetic lip-sync mouth cues JSON using Rhubarb Lip Sync."""
    rhubarb_bin = shutil.which("rhubarb")
    if not rhubarb_bin:
        raise RuntimeError("`rhubarb` binary not installed in studio-media image.")
    tmp_wav = out_json.parent / "_rhubarb_16k.wav"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(wav_path),
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(tmp_wav),
            ],
            capture_output=True,
            check=True,
        )
        proc = subprocess.run(
            [rhubarb_bin, "-f", "json", "-r", "phonetic", "-o", str(out_json), str(tmp_wav)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"rhubarb failed: {proc.stderr[-400:]}")
    finally:
        tmp_wav.unlink(missing_ok=True)
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    return {
        "ok": True,
        "cue_count": len(payload.get("mouthCues", [])),
        "duration": payload.get("metadata", {}).get("duration"),
        "path": str(out_json),
    }


def _extract_yt_video_id(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname in ("youtu.be",):
        return parsed.path.lstrip("/").split("/")[0]
    qs = parse_qs(parsed.query)
    if "v" in qs:
        return qs["v"][0]
    parts = [p for p in parsed.path.split("/") if p]
    return parts[-1] if parts else url


def research_yt_metadata(url: str) -> dict[str, Any]:
    """Extract compact YouTube metadata using yt-dlp (no download)."""
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": False}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    return {
        "ok": True,
        "title": info.get("title"),
        "channel": info.get("uploader") or info.get("channel"),
        "duration_s": info.get("duration"),
        "view_count": info.get("view_count"),
        "upload_date": info.get("upload_date"),
        "tags": (info.get("tags") or [])[:15],
        "chapters": (info.get("chapters") or [])[:12],
        "description_excerpt": str(info.get("description") or "")[:400],
    }


def research_yt_transcript(url: str) -> dict[str, Any]:
    """Fetch YouTube transcript (vi/en preferred) via youtube-transcript-api."""
    from youtube_transcript_api import YouTubeTranscriptApi

    vid = _extract_yt_video_id(url)
    api = YouTubeTranscriptApi()
    if hasattr(api, "fetch"):
        fetched = api.fetch(vid, languages=["vi", "en"])
        items = [
            {"start": round(float(s.start), 2), "text": str(s.text)} for s in list(fetched)[:200]
        ]
    else:
        raw = YouTubeTranscriptApi.get_transcript(vid, languages=["vi", "en"])
        items = [{"start": round(float(s["start"]), 2), "text": str(s["text"])} for s in raw[:200]]
    full_text = " ".join(i["text"] for i in items)
    return {
        "ok": True,
        "video_id": vid,
        "segment_count": len(items),
        "text_excerpt": full_text[:1500],
        "segments": items[:40],
    }


def deconstruct_video(url: str, work_dir: Path) -> dict[str, Any]:
    """Download reference <=360p/<=90s and extract shot pacing + 5-color palette DNA."""
    import cv2
    import numpy as np
    import yt_dlp
    from scenedetect import ContentDetector, detect

    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = work_dir / "_ref_deconstruct.mp4"
    opts = {
        "quiet": True,
        "no_warnings": True,
        "format": "worst[height<=360][ext=mp4]/worst[ext=mp4]/worst",
        "outtmpl": str(tmp_path),
        "download_ranges": lambda info, ydl: [{"start_time": 0, "end_time": 90}],
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
        if not tmp_path.exists():
            matches = list(work_dir.glob("_ref_deconstruct.*"))
            if not matches:
                raise RuntimeError("yt-dlp did not produce a reference video file.")
            tmp_path = matches[0]

        dur, _ = _probe_duration_and_has_video(tmp_path)
        scenes = detect(str(tmp_path), ContentDetector(threshold=27.0))
        cuts = [round(s[0].get_seconds(), 2) for s in scenes]
        shot_count = max(1, len(scenes))
        avg_shot_s = round(dur / shot_count, 2) if dur > 0 else 0.0

        cap = cv2.VideoCapture(str(tmp_path))
        samples: list[Any] = []
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        for i in range(6):
            if total_frames > 0:
                cap.set(cv2.CAP_PROP_POS_FRAMES, int(total_frames * (i + 0.5) / 6))
            ret, frame = cap.read()
            if ret:
                small = cv2.resize(frame, (64, 36))
                samples.append(small.reshape(-1, 3))
        cap.release()
        palette: list[str] = []
        if samples:
            pixels = np.vstack(samples).astype(np.float32)
            criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 15, 1.0)
            _, _, centers = cv2.kmeans(pixels, 5, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
            for b, g, r in centers.astype(int):
                palette.append(f"#{int(r):02x}{int(g):02x}{int(b):02x}")
        return {
            "ok": True,
            "duration_s": round(dur, 2),
            "shot_count": shot_count,
            "avg_shot_length_s": avg_shot_s,
            "cut_timestamps_s": cuts[:30],
            "dominant_palette_hex": palette,
        }
    finally:
        for p in work_dir.glob("_ref_deconstruct.*"):
            p.unlink(missing_ok=True)


def _strip_resize_params(img_url: str) -> str:
    """Strip common small thumbnail resize query flags to prefer full-res press images."""
    from urllib.parse import urlencode, urlsplit, urlunsplit

    parts = urlsplit(img_url)
    if not parts.query:
        return img_url
    qs = parse_qs(parts.query, keep_blank_values=True)
    drop_keys = {"w", "h", "width", "height", "resize", "fit", "crop", "size"}
    filtered = {k: v for k, v in qs.items() if k.lower() not in drop_keys}
    if len(filtered) == len(qs):
        return img_url
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(filtered, doseq=True), ""))


def _parse_jsonld_images(node: Any, base_url: str) -> list[dict[str, Any]]:
    from urllib.parse import urljoin

    out: list[dict[str, Any]] = []
    if isinstance(node, str) and node.strip():
        out.append({"url": urljoin(base_url, node.strip()), "width": 0, "height": 0})
    elif isinstance(node, dict):
        u = node.get("url") or node.get("contentUrl")
        if isinstance(u, str) and u.strip():
            w = int(node.get("width") or 0) if str(node.get("width") or "").isdigit() else 0
            h = int(node.get("height") or 0) if str(node.get("height") or "").isdigit() else 0
            out.append({"url": urljoin(base_url, u.strip()), "width": w, "height": h})
    elif isinstance(node, list):
        for entry in node:
            out.extend(_parse_jsonld_images(entry, base_url))
    return out


def _pick_largest_srcset(srcset: str, base_url: str) -> tuple[str | None, int]:
    from urllib.parse import urljoin

    best_url: str | None = None
    best_w = 0
    for part in srcset.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        cand = urljoin(base_url, tokens[0])
        w_val = 0
        if len(tokens) >= 2 and tokens[1].endswith("w"):
            try:
                w_val = int(tokens[1][:-1])
            except ValueError:
                w_val = 0
        if w_val >= best_w:
            best_w = w_val
            best_url = cand
    return best_url, best_w


def _parse_google_rss(url: str, max_results: int = 8) -> list[dict[str, Any]]:
    import feedparser
    import httpx

    from modal_studio.engines.provider_router import trim_text

    resp = httpx.get(
        url,
        headers={"User-Agent": "OneAllStudioMCP/1.0"},
        follow_redirects=True,
        timeout=12.0,
    )
    resp.raise_for_status()
    feed = feedparser.parse(resp.text)
    items: list[dict[str, Any]] = []
    for entry in (feed.entries or [])[:max_results]:
        src = ""
        if getattr(entry, "source", None) and getattr(entry.source, "title", None):
            src = str(entry.source.title)
        traffic = entry.get("ht_approx_traffic") if isinstance(entry, dict) else getattr(entry, "ht_approx_traffic", None)
        item: dict[str, Any] = {
            "title": trim_text(getattr(entry, "title", ""), 140),
            "url": getattr(entry, "link", ""),
            "published_at": str(getattr(entry, "published", "") or "")[:32],
            "snippet": trim_text(re.sub(r"<[^>]+>", " ", str(getattr(entry, "summary", "") or "")), 180),
        }
        if src:
            item["source"] = src
        if traffic:
            item["traffic"] = str(traffic)
        items.append(item)
    return items


def research_web_research(
    query: str = "",
    mode: str = "news",
    lang: str = "vi",
    geo: str = "VN",
    category: str = "all",
    max_results: int = 8,
    time_limit: str | None = None,
) -> dict[str, Any]:
    """Fallback web/news/trends research for hosts without native Web Search."""
    from urllib.parse import quote_plus

    import httpx

    from modal_studio.engines.provider_router import trim_text

    mode_key = str(mode or "news").lower()
    geo_code = str(geo or ("VN" if lang.lower().startswith("vi") else "US")).upper()
    limit = max(1, min(12, int(max_results or 8)))
    is_vi = lang.lower().startswith("vi") or geo_code == "VN"
    raw_tl = str(time_limit or "").strip().lower()
    tl = raw_tl if raw_tl in {"d", "w", "m", "y"} else None
    rss_when_map = {"d": "1d", "w": "7d", "m": "30d", "y": "1y"}

    if mode_key == "trends":
        items: list[dict[str, Any]] = []
        sources_used: list[str] = []
        try:
            tr_items = _parse_google_rss(
                f"https://trends.google.com/trending/rss?geo={geo_code}", max_results=limit
            )
            if tr_items:
                items.extend({**it, "source": it.get("source") or f"google_trends_{geo_code}"} for it in tr_items)
                sources_used.append("google_trends_rss")
        except Exception:
            pass

        if len(items) < limit:
            hl = "vi" if is_vi else "en-US"
            gl = "VN" if is_vi else "US"
            ceid = "VN:vi" if is_vi else "US:en"
            topic_map = {
                "tech": "TECHNOLOGY",
                "business": "BUSINESS",
                "sports": "SPORTS",
                "entertainment": "ENTERTAINMENT",
                "science": "SCIENCE",
            }
            cat = str(category or "all").lower()
            gn_url = (
                f"https://news.google.com/rss/headlines/section/topic/{topic_map[cat]}?hl={hl}&gl={gl}&ceid={ceid}"
                if cat in topic_map
                else f"https://news.google.com/rss?hl={hl}&gl={gl}&ceid={ceid}"
            )
            try:
                gn_items = _parse_google_rss(gn_url, max_results=max(3, limit - len(items)))
                if gn_items:
                    items.extend(gn_items)
                    sources_used.append("google_news_rss")
            except Exception:
                pass

        if str(category or "all").lower() in ("all", "tech") and len(items) < limit:
            try:
                hn_ids = httpx.get(
                    "https://hacker-news.firebaseio.com/v0/topstories.json", timeout=8.0
                ).json()[:4]
                for hid in hn_ids:
                    if len(items) >= limit:
                        break
                    story = httpx.get(
                        f"https://hacker-news.firebaseio.com/v0/item/{hid}.json", timeout=6.0
                    ).json()
                    if isinstance(story, dict) and story.get("title"):
                        items.append(
                            {
                                "title": trim_text(story.get("title"), 140),
                                "url": story.get("url") or f"https://news.ycombinator.com/item?id={hid}",
                                "source": "hacker_news",
                                "score": story.get("score"),
                            }
                        )
                sources_used.append("hacker_news")
            except Exception:
                pass

        return {
            "ok": bool(items),
            "mode": "trends",
            "geo": geo_code,
            "category": category,
            "sources": sources_used,
            "items": items[:limit],
        }

    q = query.strip()
    if not q:
        raise ValueError("Missing `query` for web_research mode='web'|'news'. Use mode='trends' for trending topics without a query.")

    if mode_key == "news":
        # Prefer ddgs_news first because it returns direct publisher URLs usable by find_real_media/capture_webpage.
        try:
            from ddgs import DDGS  # type: ignore[import-not-found]

            region = "vn-vi" if is_vi else "wt-wt"
            news_kw: dict[str, Any] = {"region": region, "max_results": limit}
            if tl:
                news_kw["timelimit"] = tl
            raw = list(DDGS().news(q, **news_kw))
            items = [
                {
                    "title": trim_text(r.get("title"), 140),
                    "url": r.get("url"),
                    "source": r.get("source"),
                    "published_at": str(r.get("date") or "")[:32],
                    "snippet": trim_text(r.get("body"), 180),
                }
                for r in raw[:limit]
            ]
            if items:
                out_dn: dict[str, Any] = {"ok": True, "mode": "news", "provider": "ddgs_news", "items": items}
                if tl:
                    out_dn["time_limit"] = tl
                return out_dn
        except Exception:
            pass
        hl, gl, ceid = ("vi", "VN", "VN:vi") if is_vi else ("en-US", "US", "US:en")
        rss_q = f"{q} when:{rss_when_map[tl]}" if tl else q
        try:
            items = _parse_google_rss(
                f"https://news.google.com/rss/search?q={quote_plus(rss_q)}&hl={hl}&gl={gl}&ceid={ceid}",
                max_results=limit,
            )
            if items:
                out_news: dict[str, Any] = {"ok": True, "mode": "news", "provider": "google_news_rss", "items": items}
                if tl:
                    out_news["time_limit"] = tl
                return out_news
        except Exception:
            pass
    else:
        try:
            from ddgs import DDGS  # type: ignore[import-not-found]

            region = "vn-vi" if is_vi else "us-en"
            text_kw: dict[str, Any] = {"region": region, "max_results": limit}
            if tl:
                text_kw["timelimit"] = tl
            raw = list(DDGS().text(q, **text_kw))
            items = [
                {
                    "title": trim_text(r.get("title"), 140),
                    "url": r.get("href") or r.get("url"),
                    "snippet": trim_text(r.get("body"), 180),
                }
                for r in raw[:limit]
            ]
            if items:
                out_dt: dict[str, Any] = {"ok": True, "mode": "web", "provider": "ddgs_text", "items": items}
                if tl:
                    out_dt["time_limit"] = tl
                return out_dt
        except Exception:
            pass
        # Fallback to Google News RSS
        hl, gl, ceid = ("vi", "VN", "VN:vi") if is_vi else ("en-US", "US", "US:en")
        rss_q = f"{q} when:{rss_when_map[tl]}" if tl else q
        try:
            items = _parse_google_rss(
                f"https://news.google.com/rss/search?q={quote_plus(rss_q)}&hl={hl}&gl={gl}&ceid={ceid}",
                max_results=limit,
            )
            if items:
                out_gnf: dict[str, Any] = {"ok": True, "mode": "web", "provider": "google_news_rss_fallback", "items": items}
                if tl:
                    out_gnf["time_limit"] = tl
                return out_gnf
        except Exception:
            pass

    # Optional API key fallbacks (never required)
    tavily_key = os.environ.get("TAVILY_API_KEY")
    if tavily_key:
        r = httpx.post(
            "https://api.tavily.com/search",
            json={"api_key": tavily_key, "query": q, "max_results": limit},
            timeout=12.0,
        )
        r.raise_for_status()
        items = [
            {
                "title": trim_text(x.get("title"), 140),
                "url": x.get("url"),
                "snippet": trim_text(x.get("content"), 180),
            }
            for x in (r.json().get("results") or [])[:limit]
        ]
        return {"ok": True, "mode": mode_key, "provider": "tavily", "items": items}

    brave_key = os.environ.get("BRAVE_API_KEY")
    if brave_key:
        r = httpx.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": q, "count": limit},
            headers={"X-Subscription-Token": brave_key},
            timeout=12.0,
        )
        r.raise_for_status()
        items = [
            {
                "title": trim_text(x.get("title"), 140),
                "url": x.get("url"),
                "snippet": trim_text(x.get("description"), 180),
            }
            for x in ((r.json().get("web") or {}).get("results") or [])[:limit]
        ]
        return {"ok": True, "mode": mode_key, "provider": "brave", "items": items}

    # Zero-key, zero-rate-limit Wikipedia REST/OpenSearch fallback for factual & evergreen research
    try:
        wiki_lang = "vi" if is_vi else "en"
        wiki_ua = "OneAllCloudVideoStudio/13.1 (https://oneall-studio-mcp.chibaole123a.workers.dev)"
        wr = httpx.get(
            f"https://{wiki_lang}.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": q,
                "srlimit": limit,
                "utf8": "1",
                "format": "json",
            },
            headers={"User-Agent": wiki_ua},
            timeout=10.0,
        )
        wr.raise_for_status()
        hits = ((wr.json().get("query") or {}).get("search") or [])[:limit]
        wiki_items: list[dict[str, Any]] = []
        for h in hits:
            title = str(h.get("title") or "").strip()
            if not title:
                continue
            raw_snip = re.sub(r"<[^>]+>", "", str(h.get("snippet") or ""))
            wiki_items.append(
                {
                    "title": trim_text(title, 140),
                    "url": f"https://{wiki_lang}.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}",
                    "source": f"wikipedia_{wiki_lang}",
                    "snippet": trim_text(raw_snip, 180),
                }
            )
        if wiki_items:
            return {
                "ok": True,
                "mode": mode_key,
                "provider": f"wikipedia_{wiki_lang}_fallback",
                "items": wiki_items,
            }
    except Exception:
        pass

    return {
        "ok": False,
        "mode": mode_key,
        "items": [],
        "error": "No search backend returned results (rate-limited or empty). Prefer Host-Native Web Search if available.",
    }


def _extract_article_media(
    article_url: str,
    max_results: int = 8,
    include_article_text: bool = False,
    max_text_chars: int = 2200,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from urllib.parse import urljoin

    import httpx
    from bs4 import BeautifulSoup

    from modal_studio.engines import net_safety
    from modal_studio.engines.provider_router import (
        WIKIMEDIA_USER_AGENT,
        is_watermarked_url,
        trim_text,
    )

    article_url = net_safety.validate_public_http_url(article_url)
    is_wiki = "wikipedia.org" in article_url.lower() or "wikimedia.org" in article_url.lower()
    ua = (
        WIKIMEDIA_USER_AGENT
        if is_wiki
        else (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        )
    )
    resp = httpx.get(
        article_url,
        headers={
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml",
        },
        follow_redirects=True,
        timeout=12.0,
    )
    net_safety.validate_public_http_url(str(resp.url))
    if resp.status_code in (401, 403):
        raise RuntimeError(
            f"Article returned HTTP {resp.status_code} (paywall or bot protection). Do not bypass; try find_real_media(query=...) or Playwright screenshot of a public alternative."
        )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    headline = ""
    published_at = ""
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    domain = urlparse(str(resp.url)).netloc

    def _add(url_val: str | None, mtype: str, width: int = 0, height: int = 0, origin_tag: str = "") -> None:
        if not url_val:
            return
        full_u = urljoin(str(resp.url), url_val.strip())
        if not full_u.startswith("http") or is_watermarked_url(full_u):
            return
        stream_type: str | None = None
        quality_tier: str | None = None
        if mtype == "image":
            full_u = _strip_resize_params(full_u)
            if (width and width < 250) or (height and height < 200):
                return
            low_u = full_u.lower()
            if any(
                tok in low_u
                for tok in (
                    "avatar",
                    "logo",
                    "icon",
                    "sprite",
                    "1x1",
                    "favicon",
                    "badge",
                    "share-",
                    "facebook",
                    "instagram",
                    "youtube",
                    "linkedin",
                    "twitter",
                    "x-black",
                    "x-white",
                    "/flag.",
                    "/bs4/img/",
                )
            ):
                return
            quality_tier = "hd" if (not width or width >= 800) else "archival_sd"
        else:
            path_l = urlparse(full_u).path.lower()
            if ".m3u8" in full_u.lower():
                stream_type = "hls_m3u8"
            elif path_l.endswith((".mp4", ".webm", ".mov", ".m4v")):
                stream_type = "direct_mp4"
            else:
                stream_type = "video_page"
        if full_u in seen:
            return
        seen.add(full_u)
        item: dict[str, Any] = {
            "title": trim_text(headline or domain, 90),
            "media_type": mtype,
            "download_url": full_u,
            "preview_url": full_u if mtype == "image" else None,
            "source_url": str(resp.url),
            "source": domain,
            "width": width or None,
            "height": height or None,
            "origin": origin_tag,
            "attribution": f"{domain} ({published_at[:10]})" if published_at else domain,
        }
        if quality_tier:
            item["quality_tier"] = quality_tier
        if stream_type:
            item["stream_type"] = stream_type
        candidates.append(item)

    # 1. JSON-LD NewsArticle / Article / BlogPosting
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            raw_ld = json.loads(script.string or script.text or "")
            nodes = raw_ld.get("@graph", raw_ld) if isinstance(raw_ld, dict) else raw_ld
            nodes = nodes if isinstance(nodes, list) else [nodes]
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                ntype = str(node.get("@type") or "")
                if any(t in ntype for t in ("NewsArticle", "Article", "BlogPosting", "VideoObject")):
                    headline = headline or str(node.get("headline") or node.get("name") or "")
                    published_at = published_at or str(node.get("datePublished") or "")
                    if "VideoObject" in ntype and node.get("contentUrl"):
                        _add(str(node.get("contentUrl")), "video", origin_tag="jsonld")
                    imgs = _parse_jsonld_images(node.get("image"), str(resp.url))
                    imgs.sort(key=lambda x: x["width"], reverse=True)
                    for im in imgs:
                        _add(im["url"], "image", im["width"], im["height"], origin_tag="jsonld")
        except Exception:
            continue

    # 2. Open Graph & Twitter Cards
    for prop in ("og:image:secure_url", "og:image"):
        tag = soup.find("meta", property=prop)
        if tag and tag.get("content"):
            _add(str(tag.get("content")), "image", origin_tag=prop)
    og_vid = soup.find("meta", property="og:video:secure_url") or soup.find("meta", property="og:video")
    if og_vid and og_vid.get("content"):
        _add(str(og_vid.get("content")), "video", origin_tag="og:video")
    tw_img = soup.find("meta", attrs={"name": "twitter:image"})
    if tw_img and tw_img.get("content"):
        _add(str(tw_img.get("content")), "image", origin_tag="twitter:image")
    tw_stream = soup.find("meta", attrs={"name": "twitter:player:stream"}) or soup.find(
        "meta", property="twitter:player:stream"
    )
    if tw_stream and tw_stream.get("content"):
        _add(str(tw_stream.get("content")), "video", origin_tag="twitter:player:stream")
    if not headline:
        og_t = soup.find("meta", property="og:title")
        headline = str(og_t.get("content")) if og_t and og_t.get("content") else (soup.title.get_text(strip=True) if soup.title else "")

    # 3. <article> <img> highest-res srcset & <video> <source>
    article_root = soup.find("article") or soup.find("main") or soup
    for vid in article_root.find_all("video"):
        if vid.get("src"):
            _add(str(vid.get("src")), "video", origin_tag="article_video")
        for src in vid.find_all("source"):
            if src.get("src"):
                _add(str(src.get("src")), "video", origin_tag="article_video_source")
    for img in article_root.find_all("img"):
        srcset = img.get("srcset") or img.get("data-srcset") or ""
        if srcset:
            best_u, best_w = _pick_largest_srcset(str(srcset), str(resp.url))
            _add(best_u, "image", best_w, origin_tag="srcset")
        else:
            cand_u = img.get("data-original") or img.get("data-src") or img.get("src")
            w_raw = str(img.get("width") or "")
            _add(str(cand_u) if cand_u else None, "image", int(w_raw) if w_raw.isdigit() else 0, origin_tag="article_img")
        if len(candidates) >= max_results * 2:
            break

    candidates.sort(
        key=lambda x: (
            0 if x.get("media_type") == "video" else (1 if x.get("quality_tier") == "hd" else 2),
            -int(x.get("width") or 0),
        )
    )
    meta: dict[str, Any] = {"article_url": str(resp.url), "headline": trim_text(headline, 140), "published_at": published_at[:32]}
    if include_article_text:
        og_site = soup.find("meta", property="og:site_name")
        site_name = str(og_site.get("content")).strip() if og_site and og_site.get("content") else domain
        noise_tags = {"script", "style", "nav", "aside", "footer", "header", "form", "noscript", "svg"}
        blocks: list[str] = []
        for el in article_root.find_all(["h2", "h3", "p", "li"]):
            if any(getattr(par, "name", None) in noise_tags for par in el.parents):
                continue
            txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if len(txt) >= 25:
                blocks.append(txt)
        joined = "\n".join(blocks)
        if len(joined) > max_text_chars:
            joined = joined[: max(0, max_text_chars - 3)].rstrip() + "..."
        meta["site_name"] = site_name
        meta["article_excerpt"] = joined
        meta["article_word_count"] = len(joined.split()) if joined else 0
    return meta, candidates[:max_results]


def research_find_real_media(
    url: str = "",
    query: str = "",
    media_type: str = "image",
    lang: str = "vi",
    max_results: int = 8,
    size: str = "Large",
    time_limit: str | None = None,
    orientation: str = "any",
    out_dir: Path | None = None,
    urls: list[str] | None = None,
    include_article_text: bool = False,
) -> tuple[dict[str, Any], Path | None, str | None]:
    """Unified Tier-1 real media finder: parallel article URLs OR keyword image/video search + grid."""
    from concurrent.futures import ThreadPoolExecutor

    from modal_studio.engines import provider_router

    limit = max(1, min(10, int(max_results or 8)))
    mtype = "video" if str(media_type).lower() == "video" else "image"
    items: list[dict[str, Any]] = []
    url_list = [str(u).strip() for u in (urls or []) if str(u).strip()][:4]
    if url and url.strip() and url.strip() not in url_list:
        url_list.insert(0, url.strip())
    url_list = url_list[:4]
    meta: dict[str, Any] = {"mode": "urls" if url_list else "query", "media_type": mtype}

    if url_list:
        articles_meta: list[dict[str, Any]] = []
        collected: list[dict[str, Any]] = []
        seen_u: set[str] = set()
        errors_u: list[str] = []
        text_cap = 2200 if len(url_list) <= 1 else 1300
        with ThreadPoolExecutor(max_workers=min(4, len(url_list))) as pool:
            futs = [
                pool.submit(_extract_article_media, u, limit, include_article_text, text_cap)
                for u in url_list
            ]
            for u_src, fut in zip(url_list, futs, strict=False):
                try:
                    am, ex = fut.result()
                    articles_meta.append(am)
                    for it in ex:
                        du = str(it.get("download_url") or "")
                        if du and du not in seen_u:
                            seen_u.add(du)
                            collected.append(it)
                except Exception as exc:
                    errors_u.append(f"{u_src}: {str(exc)[:120]}")
        if len(articles_meta) == 1:
            meta.update(articles_meta[0])
        else:
            meta["articles"] = articles_meta
        if errors_u:
            meta["article_errors"] = errors_u
        collected.sort(
            key=lambda x: (
                0 if x.get("media_type") == "video" else (1 if x.get("quality_tier") == "hd" else 2),
                -int(x.get("width") or 0),
            )
        )
        items = collected[:limit]
    elif query and query.strip():
        q = query.strip()
        is_vi = lang.lower().startswith("vi")
        region = "vn-vi" if is_vi else "us-en"
        if mtype == "image":
            # Detect ASCII English queries even when caller leaves default lang='vi' so search uses global region
            is_ascii_en = (not is_vi) or all(ord(ch) < 128 for ch in q)
            img_region = "wt-wt" if is_ascii_en else "vn-vi"
            q_toks = provider_router._query_tokens(q)

            def _q_press_articles() -> list[dict[str, Any]]:
                try:
                    from ddgs import DDGS  # type: ignore[import-not-found]

                    art_urls: list[str] = []
                    try:
                        for nr in list(DDGS().news(q, region=img_region, max_results=3)):
                            u = str(nr.get("url") or "").strip()
                            if u.startswith("http") and u not in art_urls:
                                art_urls.append(u)
                    except Exception:
                        pass
                    if len(art_urls) < 2:
                        try:
                            for tr in list(DDGS().text(q, region=img_region, max_results=4)):
                                u = str(tr.get("href") or tr.get("url") or "").strip()
                                if u.startswith("http") and u not in art_urls:
                                    art_urls.append(u)
                        except Exception:
                            pass
                    out_p: list[dict[str, Any]] = []
                    for u in art_urls[:3]:
                        try:
                            _am, ex_list = _extract_article_media(u, max_results=2, include_article_text=False)
                            for ex in ex_list:
                                if ex.get("media_type") == "image":
                                    ex["tier"] = 1
                                    out_p.append(ex)
                        except Exception:
                            continue
                    return out_p
                except Exception:
                    return []

            def _q_ddgs_web_images() -> list[dict[str, Any]]:
                try:
                    from ddgs import DDGS  # type: ignore[import-not-found]

                    layout = (
                        "Tall"
                        if orientation == "portrait"
                        else ("Wide" if orientation == "landscape" else None)
                    )
                    kwargs: dict[str, Any] = {
                        "region": img_region,
                        "safesearch": "moderate",
                        "max_results": max(limit * 2, 10),
                    }
                    if size and size.lower() != "any":
                        kwargs["size"] = size
                    if layout:
                        kwargs["layout"] = layout
                    if time_limit:
                        kwargs["timelimit"] = time_limit
                    out_rows: list[dict[str, Any]] = []
                    for r in list(DDGS().images(q, **kwargs)):
                        img_u = r.get("image")
                        src_u = r.get("url")
                        w = int(r.get("width") or 0)
                        h = int(r.get("height") or 0)
                        if not img_u or provider_router.is_watermarked_url(img_u) or provider_router.is_watermarked_url(src_u):
                            continue
                        if w and w < provider_router.MIN_ARCHIVAL_IMAGE_WIDTH:
                            continue
                        out_rows.append(
                            {
                                "title": provider_router.trim_text(r.get("title"), 90),
                                "download_url": img_u,
                                "preview_url": r.get("thumbnail") or img_u,
                                "source_url": src_u,
                                "source": r.get("source") or "web_image",
                                "width": w or None,
                                "height": h or None,
                                "quality_tier": "hd" if (not w or w >= provider_router.MIN_IMAGE_WIDTH) else "archival_sd",
                                "attribution": f"{r.get('source') or 'Web'} ({src_u})",
                                "tier": 2,
                            }
                        )
                    return out_rows
                except Exception:
                    return []

            merged_q: list[dict[str, Any]] = []
            seen_q: set[str] = set()
            used_sources: list[str] = []
            with ThreadPoolExecutor(max_workers=5) as pool:
                futs_q = {
                    "press_articles": pool.submit(_q_press_articles),
                    "wikimedia": pool.submit(provider_router.search_wikimedia_media, q, "image", max(3, limit // 2)),
                    "nasa": pool.submit(provider_router.search_nasa_media, q, "image", max(3, limit // 2)),
                    "openverse": pool.submit(provider_router.search_openverse_images, q, max(3, limit // 2)),
                    "ddgs_images": pool.submit(_q_ddgs_web_images),
                }
                for sname, fut in futs_q.items():
                    try:
                        res_list = fut.result()
                    except Exception:
                        res_list = []
                    if res_list:
                        used_sources.append(sname)
                    for it in res_list:
                        du = str(it.get("download_url") or "")
                        if du and du not in seen_q and not provider_router.is_watermarked_url(du):
                            seen_q.add(du)
                            merged_q.append(it)

            def _relevance_rank(it: dict[str, Any]) -> tuple[int, int, int, int]:
                hay = f"{it.get('title') or ''} {it.get('download_url') or ''} {it.get('source_url') or ''}".lower()
                rel_hits = sum(1 for tok in q_toks if tok in hay)
                is_t1 = 1 if int(it.get("tier") or 2) == 1 else 0
                is_hd = 1 if it.get("quality_tier") == "hd" else 0
                return (rel_hits, is_t1, is_hd, int(it.get("width") or 0))

            merged_q.sort(key=_relevance_rank, reverse=True)
            items = merged_q[:limit]
            if items:
                meta["provider"] = "multi_web_media"
                meta["providers_used"] = used_sources
        else:  # video
            try:
                from ddgs import DDGS  # type: ignore[import-not-found]

                kwargs = {"region": region, "safesearch": "moderate", "max_results": limit * 2}
                if time_limit:
                    kwargs["timelimit"] = time_limit
                raw = list(DDGS().videos(q, **kwargs))
                for r in raw:
                    v_u = r.get("content") or r.get("embed_url")
                    if not v_u or provider_router.is_watermarked_url(v_u):
                        continue
                    imgs = r.get("images") or {}
                    thumb = imgs.get("medium") or imgs.get("small") or imgs.get("large")
                    items.append(
                        {
                            "title": provider_router.trim_text(r.get("title"), 90),
                            "download_url": v_u,
                            "source_url": v_u,
                            "preview_url": thumb,
                            "duration": r.get("duration"),
                            "published_at": str(r.get("published") or "")[:20],
                            "source": r.get("publisher") or r.get("provider") or "web_video",
                            "attribution": r.get("publisher") or "Web Video",
                        }
                    )
                    if len(items) >= limit:
                        break
                if items:
                    meta["provider"] = "ddgs_videos"
            except Exception:
                pass
            if not items:
                try:
                    items = provider_router.search_archive_org_videos(q, count=limit)
                    if items:
                        meta["provider"] = "archive_org"
                except Exception:
                    pass
            if not items:
                try:
                    items = provider_router.search_wikimedia_media(q, media_type="video", count=limit)
                    if items:
                        meta["provider"] = "wikimedia_video"
                except Exception:
                    pass
            if not items:
                import httpx

                try:
                    resp = httpx.get(
                        "https://images-api.nasa.gov/search",
                        params={"q": q, "media_type": "video"},
                        headers={"User-Agent": "OneAllStudioMCP/1.0"},
                        timeout=12.0,
                    )
                    resp.raise_for_status()
                    items = provider_router.parse_nasa_items(resp.json(), count=limit)
                    for it in items:
                        it["download_url"] = provider_router._resolve_nasa_download_url(
                            it.get("collection_href"), "video"
                        )
                    if items:
                        meta["provider"] = "nasa_video"
                except Exception:
                    pass
    else:
        raise ValueError("Provide either `url` (article URL to extract real press media) or `query` (keyword search).")

    grid_path: Path | None = None
    grid_b64: str | None = None
    if out_dir is not None and items:
        built = provider_router.build_candidates_grid(items, out_dir / "candidates_grid.jpg")
        if built:
            grid_path, grid_b64 = built

    return {"ok": bool(items), **meta, "count": len(items), "items": items}, grid_path, grid_b64


def inspect_video_strip(
    video_path: Path, out_jpg: Path, max_frames: int = 12
) -> tuple[dict[str, Any], Path, str]:
    """Generate a <=245KB MM:SS timestamped video strip + PySceneDetect shot list & motion scores."""
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw
    from scenedetect import ContentDetector, detect

    from modal_studio.engines.provider_router import _compress_jpeg_b64

    if not video_path.exists():
        raise FileNotFoundError(f"Video file not found: {video_path}")
    probe = json.loads(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=codec_type,width,height,r_frame_rate",
                "-of",
                "json",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    dur = max(0.2, float(probe.get("format", {}).get("duration") or 0.2))
    v_stream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), {})
    has_audio = any(s.get("codec_type") == "audio" for s in probe.get("streams", []))

    raw_scenes = []
    try:
        raw_scenes = detect(str(video_path), ContentDetector(threshold=27.0))
    except Exception:
        raw_scenes = []
    shots: list[dict[str, Any]] = []
    if raw_scenes:
        for sc in raw_scenes[:20]:
            s0 = round(sc[0].get_seconds(), 2)
            s1 = round(sc[1].get_seconds(), 2)
            shots.append({"start_s": s0, "end_s": s1, "motion_score": 0.0})
    else:
        shots.append({"start_s": 0.0, "end_s": round(dur, 2), "motion_score": 0.0})

    # Compute fast frame-diff motion score per shot
    cap = cv2.VideoCapture(str(video_path))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    for sh in shots:
        s0, s1 = float(sh["start_s"]), float(sh["end_s"])
        f0 = int(s0 * fps)
        f1 = max(f0 + 1, int(min(dur - 0.05, (s0 + s1) * 0.5) * fps))
        cap.set(cv2.CAP_PROP_POS_FRAMES, f0)
        ok1, im1 = cap.read()
        cap.set(cv2.CAP_PROP_POS_FRAMES, f1)
        ok2, im2 = cap.read()
        if ok1 and ok2:
            g1 = cv2.cvtColor(cv2.resize(im1, (128, 72)), cv2.COLOR_BGR2GRAY)
            g2 = cv2.cvtColor(cv2.resize(im2, (128, 72)), cv2.COLOR_BGR2GRAY)
            sh["motion_score"] = round(float(np.mean(cv2.absdiff(g1, g2))), 2)
    cap.release()

    count = max(4, min(12, int(max_frames)))
    cols = 4 if count >= 8 else count
    rows = (count + cols - 1) // cols
    tw, th = 260, 180
    gap = 6
    canvas = Image.new("RGB", (cols * tw + (cols + 1) * gap, rows * th + (rows + 1) * gap), (12, 16, 24))
    tmp_dir = out_jpg.parent / "_inspect_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        last_im: Any | None = None
        for i in range(count):
            t = min(max(0.0, dur * (i + 0.5) / count), max(0.0, dur - 0.05))
            fp = tmp_dir / f"f_{i}.jpg"
            vf_arg = f"scale={tw}:{th}:force_original_aspect_ratio=decrease,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    f"{t:.2f}",
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    "-vf",
                    vf_arg,
                    str(fp),
                ],
                capture_output=True,
                check=False,
            )
            if not fp.exists() or fp.stat().st_size == 0:
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-sseof",
                        "-0.1",
                        "-i",
                        str(video_path),
                        "-frames:v",
                        "1",
                        "-vf",
                        vf_arg,
                        str(fp),
                    ],
                    capture_output=True,
                    check=False,
                )
            if fp.exists() and fp.stat().st_size > 0:
                im = Image.open(fp).convert("RGB")
                last_im = im.copy()
            elif last_im is not None:
                im = last_im.copy()
            else:
                im = Image.new("RGB", (tw, th), (12, 16, 24))
            draw = ImageDraw.Draw(im)
            mm, ss = int(t // 60), t % 60
            stamp = f"{mm:02d}:{ss:04.1f}"
            draw.rectangle([4, 4, 78, 24], fill=(0, 0, 0))
            draw.text((8, 8), stamp, fill=(250, 204, 21))
            canvas.paste(im, (gap + (i % cols) * (tw + gap), gap + (i // cols) * (th + gap)))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    raw_jpg, b64 = _compress_jpeg_b64(canvas, max_bytes=245_000)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw_jpg)
    info = {
        "ok": True,
        "video_path": str(video_path),
        "duration_s": round(dur, 3),
        "width": v_stream.get("width"),
        "height": v_stream.get("height"),
        "has_audio": has_audio,
        "shot_count": len(shots),
        "shots": shots,
        "strip_bytes": len(raw_jpg),
    }
    return info, out_jpg, b64


def extract_best_thumbnail(
    video_path: Path,
    out_jpg: Path,
    time_s: float | None = None,
    custom_path: Path | None = None,
    caption_intervals: list[tuple[float, float]] | None = None,
    avoid_times: list[float] | None = None,
    avoid_pad_s: float = 0.45,
) -> Path:
    """Export crisp full-HD thumbnail.jpg from custom cover, timestamp, or hook/caption-free frame avoiding xfade seams."""
    import cv2
    from PIL import Image

    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    if custom_path is not None and custom_path.exists():
        img = Image.open(custom_path).convert("RGB")
        img.save(out_jpg, format="JPEG", quality=92, optimize=True)
        return out_jpg

    if time_s is not None and float(time_s) >= 0.0:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{float(time_s):.2f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(out_jpg),
            ],
            capture_output=True,
            check=True,
        )
        return out_jpg

    # Auto-pick sharpest frame preferring opening hook (0.5..5.5s) and caption-free moments.
    cap = cv2.VideoCapture(str(video_path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    dur_s = (total / fps) if (total > 0 and fps > 0) else 0.0
    intervals = sorted((float(a), float(b)) for a, b in (caption_intervals or []) if float(b) > float(a))
    best_frame = None
    best_score = -1.0
    if total > 0 and dur_s > 0.2:
        cand_times: list[float] = []
        hook_end = min(5.5, max(0.8, dur_s * 0.35))
        for i in range(6):
            cand_times.append(0.6 + (hook_end - 0.6) * (i / 5.0))
        for i in range(6):
            cand_times.append(dur_s * (0.2 + 0.65 * (i / 5.0)))
        if intervals:
            prev_end = 0.4
            for cs, ce in intervals:
                if cs - prev_end >= 0.45:
                    cand_times.append(0.5 * (prev_end + cs))
                prev_end = max(prev_end, ce)
        cuts = [float(x) for x in (avoid_times or []) if float(x) >= 0.0]
        seen_idx: set[int] = set()
        fallback_frame = None
        fallback_score = -1.0
        for t in cand_times:
            near_cut = any(abs(t - ct) <= avoid_pad_s for ct in cuts)
            idx = max(0, min(total - 1, int(round(t * fps))))
            if idx in seen_idx:
                continue
            seen_idx.add(idx)
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ret, frame = cap.read()
            if not ret:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            if float(gray.mean()) < 18.0:
                continue
            sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            score = sharp
            if 0.5 <= t <= 5.5:
                score *= 1.35
            if intervals:
                in_caption = any(cs <= t <= ce for cs, ce in intervals)
                score *= 0.75 if in_caption else 1.25
            if near_cut:
                penalized = score * 0.1
                if penalized > fallback_score:
                    fallback_score = penalized
                    fallback_frame = frame
                continue
            if score > best_score:
                best_score = score
                best_frame = frame
        if best_frame is None and fallback_frame is not None:
            best_frame = fallback_frame
    cap.release()
    if best_frame is not None:
        cv2.imwrite(str(out_jpg), best_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        return out_jpg
    subprocess.run(
        ["ffmpeg", "-y", "-ss", "0.5", "-i", str(video_path), "-frames:v", "1", "-q:v", "2", str(out_jpg)],
        capture_output=True,
        check=True,
    )
    return out_jpg
