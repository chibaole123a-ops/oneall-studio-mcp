"""Torch-free studio audio pipeline: VieNeu/Kokoro ONNX TTS, faster-whisper, aubio+scipy beats/best_start_s, clip_audio, 2-Pass loudnorm."""

from __future__ import annotations

import difflib
import json
import math
import os
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

from modal_studio.config import ALLOWED_FPS, DELIVERY_PROFILES, SAFE_ZONES, VOICE_PRESETS

# In-process warm model caches (reused across calls while container stays warm).
_VIENEU_CACHE: Any | None = None
_KOKORO_CACHE: dict[tuple[str, str], Any] = {}
_WHISPER_CACHE: dict[tuple[str, str], Any] = {}


def _fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


ALLOWED_XFADE_TRANSITIONS = {
    "fade",
    "fadeblack",
    "fadewhite",
    "wipeleft",
    "wiperight",
    "slideleft",
    "slideright",
    "smoothleft",
    "smoothright",
    "circleopen",
    "dissolve",
    "zoomin",
}


def _probe_video_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    ).strip()
    return max(0.1, float(out or 0.1))


def order_scene_clips(
    scenes_cache: Path, storyboard: dict[str, Any] | None = None
) -> list[tuple[Path, dict[str, Any]]]:
    """Return (clip_path, scene_dict) pairs ordered strictly by storyboard.json scenes."""
    if not scenes_cache.exists():
        return []
    all_mp4s = sorted(scenes_cache.glob("*.mp4"))
    scenes = [s for s in ((storyboard or {}).get("scenes") or []) if isinstance(s, dict)]
    if not scenes:
        return [(p, {}) for p in all_mp4s]

    ordered: list[tuple[Path, dict[str, Any]]] = []
    for idx, sc in enumerate(scenes, start=1):
        sid = str(sc.get("id", f"scene_{idx:02d}"))
        matches = sorted(
            [p for p in all_mp4s if p.name.startswith(f"{sid}_") or p.stem == sid],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if matches:
            ordered.append((matches[0], sc))
    return ordered if ordered else [(p, {}) for p in all_mp4s]


def _parse_scene_transition(scene: dict[str, Any]) -> tuple[str | None, float]:
    raw = scene.get("transition") or (scene.get("visual") or {}).get("transition")
    if isinstance(raw, str) and raw.lower() in ALLOWED_XFADE_TRANSITIONS:
        return raw.lower(), 0.4
    if isinstance(raw, dict):
        t_name = str(raw.get("type") or "").lower()
        t_dur = max(0.1, min(1.5, float(raw.get("duration_s", 0.4))))
        if t_name in ALLOWED_XFADE_TRANSITIONS:
            return t_name, t_dur
    return None, 0.0


def concat_clips_with_transitions(
    clip_entries: list[tuple[Path, dict[str, Any]]],
    out_mp4: Path,
    fps: int = 30,
    width: int | None = None,
    height: int | None = None,
    auto_pad_xfade: bool = True,
    target_audio_dur: float | None = None,
) -> dict[str, Any]:
    """Concatenate ordered clips via fast copy or chained FFmpeg xfade transitions with auto-padding."""
    if not clip_entries:
        raise RuntimeError("No clips supplied to concat_clips_with_transitions.")
    durations = [_probe_video_duration(p) for p, _sc in clip_entries]
    has_transition = any(_parse_scene_transition(sc)[0] is not None for _p, sc in clip_entries[1:])
    if len(clip_entries) == 1 or not has_transition:
        concat_list = out_mp4.parent / "_concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{c.as_posix()}'" for c, _sc in clip_entries), encoding="utf-8"
        )
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(concat_list),
                    "-c",
                    "copy",
                    str(out_mp4),
                ],
                capture_output=True,
                check=True,
            )
        finally:
            concat_list.unlink(missing_ok=True)
        cursor = 0.0
        timeline: list[dict[str, Any]] = []
        for idx, ((_p, sc), d) in enumerate(zip(clip_entries, durations, strict=False), start=1):
            sid = str(sc.get("id", f"scene_{idx:02d}"))
            timeline.append(
                {
                    "id": sid,
                    "start_s": round(cursor, 3),
                    "end_s": round(cursor + d, 3),
                    "duration_s": round(d, 3),
                }
            )
            cursor += d
        return {
            "mode": "concat_copy",
            "clip_count": len(clip_entries),
            "transitions_applied": 0,
            "auto_padded": False,
            "total_duration_s": round(cursor, 3),
            "scene_timeline": timeline,
        }

    transitions: list[tuple[str, float]] = []
    for i in range(1, len(clip_entries)):
        t_name, t_dur = _parse_scene_transition(clip_entries[i][1])
        if t_name is None:
            t_name, t_dur = "fade", 0.08
        safe_dur = min(t_dur, max(0.05, durations[i] * 0.45), max(0.05, durations[i - 1] * 0.45))
        transitions.append((t_name, round(safe_dur, 3)))

    sum_overlap = sum(d for _, d in transitions)
    raw_xfade_total = sum(durations) - sum_overlap
    # Guard against double-padding if the caller already padded clips to match target audio.
    should_pad = bool(auto_pad_xfade) and (
        target_audio_dur is None or raw_xfade_total < (target_audio_dur - 0.1)
    )

    inputs: list[str] = []
    fc: list[str] = []
    eff_durations = list(durations)
    for i, (p, _sc) in enumerate(clip_entries):
        inputs += ["-i", str(p)]
        scale_chain = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
            if width and height
            else ""
        )
        pad_chain = ""
        if should_pad and i < len(clip_entries) - 1:
            pad_s = transitions[i][1]
            pad_chain = f",tpad=stop_mode=clone:stop_duration={pad_s:.3f}"
            eff_durations[i] += pad_s
        fc.append(f"[{i}:v]{scale_chain}fps={fps},settb=AVTB,format=yuv420p,setsar=1{pad_chain}[v{i}]")

    cur_label = "v0"
    running_dur = eff_durations[0]
    timeline = [
        {
            "id": str(clip_entries[0][1].get("id", "scene_01")),
            "start_s": 0.0,
            "end_s": round(durations[0], 3),
            "duration_s": round(durations[0], 3),
        }
    ]
    applied = 0
    for i in range(1, len(clip_entries)):
        t_name, safe_dur = transitions[i - 1]
        offset = max(0.05, round(running_dur - safe_dur, 3))
        out_label = f"xf{i}"
        fc.append(
            f"[{cur_label}][v{i}]xfade=transition={t_name}:duration={safe_dur:.3f}:offset={offset:.3f}[{out_label}]"
        )
        cur_label = out_label
        running_dur = offset + eff_durations[i]
        sid = str(clip_entries[i][1].get("id", f"scene_{i + 1:02d}"))
        timeline.append(
            {
                "id": sid,
                "start_s": round(offset, 3),
                "end_s": round(offset + durations[i], 3),
                "duration_s": round(durations[i], 3),
            }
        )
        applied += 1

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(fc),
            "-map",
            f"[{cur_label}]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "18",
            "-an",
            str(out_mp4),
        ],
        capture_output=True,
        check=True,
    )
    return {
        "mode": "xfade",
        "clip_count": len(clip_entries),
        "transitions_applied": applied,
        "auto_padded": should_pad,
        "total_duration_s": round(running_dur, 3),
        "scene_timeline": timeline,
    }


def _chunk_caption_words(
    clean_words: list[dict[str, Any]],
    max_words_per_line: int = 4,
    max_chars_per_line: int = 24,
    pause_break_s: float = 0.35,
) -> list[list[dict[str, Any]]]:
    """Split word timestamps cleanly on punctuation, pauses >= 0.35s, or length caps."""
    if not clean_words:
        return []
    punct_end_re = re.compile(r"[.!?;:,…]$")
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for idx, w in enumerate(clean_words):
        txt = str(w.get("word", "")).strip()
        if not txt:
            continue
        if cur:
            prev_end = float(cur[-1].get("end", 0.0))
            cur_start = float(w.get("start", prev_end))
            projected_len = sum(len(str(x.get("word", "")).strip()) for x in cur) + len(cur) + len(txt)
            if (
                (cur_start - prev_end) >= pause_break_s
                or len(cur) >= max(1, max_words_per_line)
                or projected_len > max_chars_per_line
            ):
                chunks.append(cur)
                cur = []
        cur.append(w)
        if punct_end_re.search(txt):
            chunks.append(cur)
            cur = []
        elif idx == len(clean_words) - 1 and cur:
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def generate_ass_subtitles(
    words: list[dict[str, Any]],
    out_ass: Path,
    safe_zone: str = "universal_9x16",
    width: int = 1080,
    height: int = 1920,
    words_per_line: int = 4,
    font_name: str = "Be Vietnam Pro",
    caption_style: str = "word_highlight",
    custom_captions: list[dict[str, Any]] | None = None,
) -> Path | None:
    """Generate centered UTF-8 ASS captions breaking cleanly on punctuation & pauses."""
    style_key = str(caption_style or "word_highlight").lower()
    if style_key == "none":
        return None
    sz = SAFE_ZONES.get(safe_zone, SAFE_ZONES["universal_9x16"])
    margin_v = max(24, int(round(sz["bottom"] * height / sz["height"])))
    margin_l = max(24, int(round(sz["left"] * width / sz["width"])))
    margin_r = max(24, int(round(sz["right"] * width / sz["width"])))
    # Enforce symmetric horizontal margins so Alignment=2 is always strictly centered.
    margin_lr = max(margin_l, margin_r)
    font_size = max(28, int(round(height * (0.032 if style_key == "minimal_cinema" else 0.035))))

    if style_key == "clean_box":
        style_line = (
            f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H00FFFFFF,&H00000000,"
            f"&H880A0F1A,-1,0,0,0,100,100,0,0,3,8,0,2,{margin_lr},{margin_lr},{margin_v},1"
        )
    elif style_key == "minimal_cinema":
        style_line = (
            f"Style: Default,{font_name},{font_size},&H00F8FAFC,&H00F8FAFC,&H000A0F1A,"
            f"&H66000000,0,0,0,0,100,100,0.4,0,1,2,1,2,{margin_lr},{margin_lr},{margin_v},1"
        )
    elif style_key == "editorial_light":
        style_line = (
            f"Style: Default,{font_name},{max(26, int(round(height * 0.030)))},&H002A2016,&H002A2016,&H55E0EDF4,"
            f"&H00000000,0,0,0,0,100,100,0.2,0,1,2,0,2,{margin_lr},{margin_lr},{margin_v},1"
        )
    elif style_key == "editorial_dark":
        style_line = (
            f"Style: Default,{font_name},{max(26, int(round(height * 0.030)))},&H00ECF4F8,&H00ECF4F8,&H881C120A,"
            f"&H44000000,0,0,0,0,100,100,0.25,0,1,1.5,1.5,2,{margin_lr},{margin_lr},{margin_v},1"
        )
    else:  # word_highlight
        style_line = (
            f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H0000FFFF,&H00081018,"
            f"&H80000000,-1,0,0,0,100,100,0,0,1,4,2,2,{margin_lr},{margin_lr},{margin_v},1"
        )

    header = "\n".join(
        [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {width}",
            f"PlayResY: {height}",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            style_line,
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )

    speaker_palette = ("&H00FFFFFF&", "&H00FFE082&", "&H0080DEEA&", "&H00A5D6A7&")
    speaker_colors: dict[str, str] = {}

    def _speaker_tag(speaker: str | None) -> str:
        if not speaker:
            return ""
        key = str(speaker).strip()
        if not key:
            return ""
        if key not in speaker_colors:
            speaker_colors[key] = speaker_palette[len(speaker_colors) % len(speaker_palette)]
        return r"{\c" + speaker_colors[key] + "}"

    raw_events: list[tuple[float, str]] = []
    valid_custom = [
        e
        for e in (custom_captions or [])
        if isinstance(e, dict) and str(e.get("text") or "").strip()
    ]
    if valid_custom:
        clean_whisper_words = [w for w in (words or []) if str(w.get("word", "")).strip()]
        for entry in valid_custom:
            text = str(entry.get("text") or "").strip().replace("{", "").replace("}", "")
            start_t = max(0.0, float(entry.get("start_s", 0.0)))
            end_t = max(start_t + 0.3, float(entry.get("end_s", start_t + 1.5)))
            sp = entry.get("speaker")
            tag = _speaker_tag(str(sp)) if sp else ""
            prefix = f"{sp}: " if sp and str(sp).strip() else ""
            if style_key == "word_highlight":
                tokens_txt = [t for t in text.split() if t]
                if not tokens_txt:
                    continue
                span_whisper = [
                    w
                    for w in clean_whisper_words
                    if (start_t - 0.15)
                    <= 0.5 * (float(w.get("start", 0.0)) + float(w.get("end", 0.0)))
                    <= (end_t + 0.15)
                ]
                mapped_words: list[dict[str, Any]] = []
                use_whisper_align = (
                    len(span_whisper) > 0
                    and abs(len(span_whisper) - len(tokens_txt)) <= max(1, int(round(len(tokens_txt) * 0.15)))
                    and len(span_whisper) == len(tokens_txt)
                )
                if use_whisper_align:
                    for tok, ww in zip(tokens_txt, span_whisper, strict=False):
                        ws = max(start_t, min(end_t - 0.05, float(ww.get("start", start_t))))
                        we = max(ws + 0.08, min(end_t, float(ww.get("end", ws + 0.2))))
                        mapped_words.append({"word": tok, "start": ws, "end": we})
                else:
                    weights = [max(1, len(re.sub(r"[^\w]", "", tok))) for tok in tokens_txt]
                    total_w = float(sum(weights))
                    cursor = start_t
                    dur_total = max(0.3, end_t - start_t)
                    for idx_tok, (tok, wt) in enumerate(zip(tokens_txt, weights, strict=False)):
                        seg_d = dur_total * (wt / total_w)
                        we = end_t if idx_tok == len(tokens_txt) - 1 else min(end_t, cursor + seg_d)
                        mapped_words.append({"word": tok, "start": cursor, "end": max(cursor + 0.06, we)})
                        cursor = we
                sub_chunks = _chunk_caption_words(
                    mapped_words,
                    max_words_per_line=max(1, words_per_line),
                    max_chars_per_line=26,
                    pause_break_s=0.6,
                )
                for chunk in sub_chunks:
                    for active_idx, active_w in enumerate(chunk):
                        ws = float(active_w.get("start", start_t))
                        we = max(ws + 0.12, float(active_w.get("end", ws + 0.2)))
                        parts: list[str] = []
                        for j, w_item in enumerate(chunk):
                            wtxt = str(w_item.get("word", "")).strip()
                            if j == active_idx:
                                parts.append(r"{\c&H0000FFFF&}" + wtxt + r"{\c&H00FFFFFF&}")
                            else:
                                parts.append(wtxt)
                        raw_events.append(
                            (
                                ws,
                                f"Dialogue: 0,{_fmt_ass_time(ws)},{_fmt_ass_time(we)},Default,,0,0,0,,{tag}{prefix}{' '.join(parts)}",
                            )
                        )
            else:
                raw_events.append(
                    (
                        start_t,
                        f"Dialogue: 0,{_fmt_ass_time(start_t)},{_fmt_ass_time(end_t)},Default,,0,0,0,,{tag}{prefix}{text}",
                    )
                )
    else:
        clean_words = [w for w in (words or []) if str(w.get("word", "")).strip()]
        chunks = _chunk_caption_words(clean_words, max_words_per_line=max(1, words_per_line))

        for chunk in chunks:
            if style_key == "word_highlight":
                for active_idx, active_w in enumerate(chunk):
                    start_t = float(active_w.get("start", 0.0))
                    end_t = float(active_w.get("end", start_t + 0.25))
                    if end_t <= start_t:
                        end_t = start_t + 0.15
                    tokens: list[str] = []
                    for j, w in enumerate(chunk):
                        txt = str(w.get("word", "")).strip().replace("{", "").replace("}", "")
                        if j == active_idx:
                            tokens.append(r"{\c&H0000FFFF&}" + txt + r"{\c&H00FFFFFF&}")
                        else:
                            tokens.append(txt)
                    raw_events.append(
                        (
                            start_t,
                            f"Dialogue: 0,{_fmt_ass_time(start_t)},{_fmt_ass_time(end_t)},Default,,0,0,0,,{' '.join(tokens)}",
                        )
                    )
            else:
                start_t = float(chunk[0].get("start", 0.0))
                end_t = max(start_t + 0.3, float(chunk[-1].get("end", start_t + 0.6)))
                line_text = " ".join(
                    str(w.get("word", "")).strip().replace("{", "").replace("}", "") for w in chunk
                )
                sp = chunk[0].get("speaker")
                tag = _speaker_tag(str(sp)) if sp else ""
                raw_events.append(
                    (
                        start_t,
                        f"Dialogue: 0,{_fmt_ass_time(start_t)},{_fmt_ass_time(end_t)},Default,,0,0,0,,{tag}{line_text}",
                    )
                )

    if not raw_events:
        return None
    raw_events.sort(key=lambda pair: pair[0])
    events = [line for _, line in raw_events]
    out_ass.parent.mkdir(parents=True, exist_ok=True)
    out_ass.write_text(header + "\n" + "\n".join(events) + "\n", encoding="utf-8")
    return out_ass


def _normalize_to_48k_wav(src: Path, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".norm48.wav") if src.resolve() == dst.resolve() else dst
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(src),
            "-ar",
            "48000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(tmp),
        ],
        capture_output=True,
        check=True,
    )
    if tmp != dst:
        tmp.replace(dst)
    return dst


def _norm_voice_key(s: str) -> str:
    """Normalize Vietnamese voice name/slug for accent- and separator-insensitive matching."""
    nfkd = unicodedata.normalize("NFKD", s.replace("đ", "d").replace("Đ", "D"))
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"[\s_\-]+", "", stripped).lower()


def _resolve_vieneu_voice(tts: Any, requested_voice: str | None) -> tuple[Any | None, str]:
    """Resolve a VieNeu preset voice safely without ever falling back to comedy presets like 'Adam bựa'."""
    default_voice = str(VOICE_PRESETS["vieneu"]["default_voice"])
    raw_req = str(requested_voice or "").strip()
    target_id = raw_req or default_voice
    available: list[str] = []
    if hasattr(tts, "list_preset_voices"):
        try:
            raw_voices = tts.list_preset_voices() or []
            for entry in raw_voices:
                if isinstance(entry, str):
                    available.append(entry)
                elif isinstance(entry, (tuple, list)) and len(entry) >= 2:
                    available.append(str(entry[1]))
                elif isinstance(entry, dict):
                    vid = entry.get("id") or entry.get("voice_id") or entry.get("name")
                    if vid:
                        available.append(str(vid))
        except Exception:
            available = []

    norm_map = {_norm_voice_key(nm): nm for nm in available if nm}
    candidates: list[str] = []

    def _add_candidate(name: str) -> None:
        if not name:
            return
        if name not in candidates:
            candidates.append(name)
        mapped = norm_map.get(_norm_voice_key(name))
        if mapped and mapped not in candidates:
            candidates.append(mapped)

    # 1. Requested voice (exact or ASCII slug match)
    _add_candidate(target_id)
    # 2. Safe studio default ('Trúc Ly') & recommended editorial presets
    _add_candidate(default_voice)
    for preset in VOICE_PRESETS["vieneu"].get("presets") or []:
        if str(preset.get("tier") or "") == "recommended":
            _add_candidate(str(preset.get("id") or ""))
    # 3. Remaining non-specialty voices (never fall back blindly to 'Adam bựa' unless explicitly asked)
    specialty_keys = {
        _norm_voice_key(str(p.get("id") or ""))
        for p in (VOICE_PRESETS["vieneu"].get("presets") or [])
        if str(p.get("tier") or "") == "specialty"
    }
    req_key = _norm_voice_key(raw_req)
    for nm in available:
        nk = _norm_voice_key(nm)
        if nk in specialty_keys and nk != req_key:
            continue
        if ("adam" in nk or "bua" in nk) and nk != req_key:
            continue
        if nm not in candidates:
            candidates.append(nm)
    for nm in available:
        if nm not in candidates:
            candidates.append(nm)

    if hasattr(tts, "get_preset_voice"):
        for cand in candidates:
            if not cand:
                continue
            try:
                return tts.get_preset_voice(cand), cand
            except Exception:
                continue
    return None, (candidates[0] if candidates else default_voice)


def _ensure_kokoro_assets(cache_dir: Path) -> tuple[Path, Path]:
    import httpx

    cache_dir.mkdir(parents=True, exist_ok=True)
    model_path = cache_dir / "kokoro-v1.0.onnx"
    voices_path = cache_dir / "voices-v1.0.bin"
    targets = [
        (
            model_path,
            [
                "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
                "https://github.com/thewh1teagle/kokoro-onnx/releases/latest/download/kokoro-v1.0.onnx",
            ],
            10_000_000,
        ),
        (
            voices_path,
            [
                "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
                "https://github.com/thewh1teagle/kokoro-onnx/releases/latest/download/voices-v1.0.bin",
            ],
            100_000,
        ),
    ]
    for dest, urls, min_bytes in targets:
        if dest.exists() and dest.stat().st_size >= min_bytes:
            continue
        last_err: Exception | None = None
        for url in urls:
            try:
                tmp = dest.with_suffix(dest.suffix + ".part")
                with httpx.Client(follow_redirects=True, timeout=180.0) as client:
                    with client.stream("GET", url) as resp:
                        resp.raise_for_status()
                        with tmp.open("wb") as fh:
                            for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                                fh.write(chunk)
                if tmp.stat().st_size >= min_bytes:
                    tmp.replace(dest)
                    last_err = None
                    break
                tmp.unlink(missing_ok=True)
            except Exception as exc:
                last_err = exc
        if last_err is not None or not dest.exists():
            raise RuntimeError(f"Failed downloading Kokoro asset `{dest.name}`: {last_err}")
    return model_path, voices_path


def generate_tts(
    text: str,
    engine: str = "vieneu",
    voice: str | None = None,
    out_wav: Path = Path("out.wav"),
    cache_root: Path | None = None,
    ref_audio_path: str | None = None,
    ref_text: str | None = None,
    speed: float = 1.0,
    lang: str = "en-us",
) -> dict[str, Any]:
    """Generate 48kHz mono WAV using torch-free VieNeu-TTS v3 Turbo or Kokoro-ONNX (zero edge-tts)."""
    selected_engine = str(engine or "vieneu").strip().lower()
    if selected_engine not in ("vieneu", "kokoro"):
        raise ValueError(
            f"Unsupported TTS engine '{engine}'. Valid engines: 'vieneu' "
            "(Vietnamese + native EN-VI code-switching, 48kHz) or 'kokoro' "
            "(multilingual EN/JA/ZH/FR/ES/HI/IT/PT). Note: edge-tts has been removed."
        )
    out_wav.parent.mkdir(parents=True, exist_ok=True)

    if selected_engine == "vieneu":
        phys_cores = str(max(1, min(4, os.cpu_count() or 4)))
        os.environ.setdefault("OMP_NUM_THREADS", phys_cores)
        os.environ.setdefault("MKL_NUM_THREADS", phys_cores)
        if cache_root is not None:
            vn_cache = cache_root / "vieneu"
            vn_cache.mkdir(parents=True, exist_ok=True)
            os.environ.setdefault("HF_HOME", str(vn_cache))
            os.environ.setdefault("HUGGINGFACE_HUB_CACHE", str(vn_cache / "hub"))
        import vieneu  # type: ignore[import-not-found]

        tmp_raw = out_wav.with_suffix(".vieneu_raw.wav")
        cls = getattr(vieneu, "Vieneu", None) or getattr(vieneu, "VieNeuTTS", None)
        global _VIENEU_CACHE
        if cls is not None:
            if _VIENEU_CACHE is None or (isinstance(cls, type) and not isinstance(_VIENEU_CACHE, cls)):
                _VIENEU_CACHE = cls()
            tts = _VIENEU_CACHE
            resolved_voice, voice_id = (
                (None, "cloned")
                if ref_audio_path
                else _resolve_vieneu_voice(tts, voice)
            )
            infer_kwargs: dict[str, Any] = {"text": text}
            if ref_audio_path and Path(ref_audio_path).exists():
                infer_kwargs["ref_audio"] = str(ref_audio_path)
                if ref_text:
                    infer_kwargs["ref_text"] = str(ref_text)
            elif resolved_voice is not None:
                infer_kwargs["voice"] = resolved_voice
            try:
                audio = tts.infer(**infer_kwargs)
            except TypeError:
                # Fallback signature if installed SDK accepts only text/voice.
                if "voice" in infer_kwargs:
                    audio = tts.infer(text=text, voice=infer_kwargs["voice"])
                else:
                    audio = tts.infer(text=text)
            tts.save(audio, str(tmp_raw))
            _normalize_to_48k_wav(tmp_raw, out_wav)
            tmp_raw.unlink(missing_ok=True)
            res_payload: dict[str, Any] = {
                "ok": True,
                "engine": "vieneu",
                "voice": voice_id,
                "sample_rate_hz": 48000,
                "path": str(out_wav),
            }
            if voice and not ref_audio_path and _norm_voice_key(voice) != _norm_voice_key(voice_id):
                res_payload["voice_fallback_warning"] = (
                    f"Requested voice '{voice}' not found in VieNeu presets; safely fell back to '{voice_id}'."
                )
            return res_payload
        if hasattr(vieneu, "synthesize"):
            vid = voice or str(VOICE_PRESETS["vieneu"]["default_voice"])
            vieneu.synthesize(text=text, voice=vid, output=str(tmp_raw))
            _normalize_to_48k_wav(tmp_raw, out_wav)
            tmp_raw.unlink(missing_ok=True)
            return {
                "ok": True,
                "engine": "vieneu",
                "voice": vid,
                "sample_rate_hz": 48000,
                "path": str(out_wav),
            }
        raise RuntimeError("Installed `vieneu` package does not expose Vieneu/VieNeuTTS/synthesize.")

    # Kokoro-ONNX (82M, Apache 2.0, torch-free CPU)
    import soundfile as sf
    from kokoro_onnx import Kokoro  # type: ignore[import-not-found]

    k_cache = (cache_root / "kokoro") if cache_root is not None else Path("/tmp/kokoro_cache")
    model_path, voices_path = _ensure_kokoro_assets(k_cache)
    k_key = (str(model_path), str(voices_path))
    if k_key not in _KOKORO_CACHE:
        _KOKORO_CACHE[k_key] = Kokoro(str(model_path), str(voices_path))
    kokoro = _KOKORO_CACHE[k_key]
    k_voice = (voice or str(VOICE_PRESETS["kokoro"]["default_voice"])).strip()
    safe_speed = max(0.5, min(2.0, float(speed or 1.0)))
    samples, sr = kokoro.create(text, voice=k_voice, speed=safe_speed, lang=str(lang or "en-us"))
    tmp_raw = out_wav.with_suffix(".kokoro_raw.wav")
    sf.write(str(tmp_raw), samples, int(sr))
    _normalize_to_48k_wav(tmp_raw, out_wav)
    tmp_raw.unlink(missing_ok=True)
    return {
        "ok": True,
        "engine": "kokoro",
        "voice": k_voice,
        "lang": lang,
        "sample_rate_hz": 48000,
        "path": str(out_wav),
    }


def generate_segmented_tts(
    segments: list[dict[str, Any]],
    out_wav: Path,
    cache_root: Path | None = None,
    default_engine: str = "vieneu",
    default_voice: str | None = None,
) -> dict[str, Any]:
    """Synthesize multi-speaker dialogue lines interleaved with exact 0ms clip_pause windows."""
    if not segments:
        raise ValueError("`segments` must be a non-empty list.")
    tmp_dir = out_wav.parent / "_seg_tts"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    seg_cache_dir = out_wav.parent / "seg_cache"
    seg_cache_dir.mkdir(parents=True, exist_ok=True)
    chunk_files: list[Path] = []
    segments_meta: list[dict[str, Any]] = []
    display_parts: list[str] = []
    cursor_s = 0.0
    cache_hits = 0
    cache_misses = 0
    try:
        for idx, seg in enumerate(segments):
            if not isinstance(seg, dict):
                continue
            seg_type = str(seg.get("type") or "speech").lower()
            seg_wav = tmp_dir / f"seg_{idx:03d}.wav"
            if seg_type == "clip_pause":
                dur_s = max(0.1, float(seg.get("duration_s", 1.0)))
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        "anullsrc=r=48000:cl=mono",
                        "-t",
                        f"{dur_s:.3f}",
                        "-c:a",
                        "pcm_s16le",
                        str(seg_wav),
                    ],
                    capture_output=True,
                    check=True,
                )
                chunk_files.append(seg_wav)
                segments_meta.append(
                    {
                        "index": idx,
                        "type": "clip_pause",
                        "scene_id": seg.get("scene_id"),
                        "speaker": None,
                        "start_s": round(cursor_s, 3),
                        "end_s": round(cursor_s + dur_s, 3),
                    }
                )
                cursor_s += dur_s
                continue

            script = str(seg.get("script") or seg.get("text") or "").strip()
            if not script:
                continue
            seg_engine = str(seg.get("engine") or default_engine or "vieneu")
            seg_voice = seg.get("voice") or default_voice
            seg_display = str(seg.get("display_script") or seg.get("display_text") or script).strip()
            speaker = str(seg.get("speaker") or f"speaker_{idx + 1}").strip()
            seg_speed = float(seg.get("speed", 1.0) or 1.0)
            seg_lang = str(seg.get("lang") or ("vi" if seg_engine == "vieneu" else "en-us"))
            ref_path_str = str(seg.get("ref_audio_path") or "")
            ref_sig = ""
            if ref_path_str and Path(ref_path_str).exists():
                try:
                    rst = Path(ref_path_str).stat()
                    ref_sig = f"{Path(ref_path_str).name}:{rst.st_size}"
                except OSError:
                    ref_sig = ref_path_str
            import hashlib
            import shutil as _shutil

            cache_key = hashlib.sha256(
                json.dumps(
                    {
                        "v": 1,
                        "text": script,
                        "engine": seg_engine,
                        "voice": str(seg_voice or ""),
                        "speed": round(seg_speed, 3),
                        "lang": seg_lang,
                        "ref": ref_sig,
                        "ref_text": str(seg.get("ref_text") or ""),
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()[:20]
            cached_wav = seg_cache_dir / f"{cache_key}.wav"
            cached_meta_p = seg_cache_dir / f"{cache_key}.json"
            if cached_wav.exists() and cached_wav.stat().st_size > 1024:
                _shutil.copy2(cached_wav, seg_wav)
                tts_info = {"engine": seg_engine, "voice": seg_voice}
                if cached_meta_p.exists():
                    try:
                        tts_info = json.loads(cached_meta_p.read_text(encoding="utf-8"))
                    except Exception:
                        pass
                cache_hits += 1
            else:
                tts_info = generate_tts(
                    text=script,
                    engine=seg_engine,
                    voice=seg_voice,
                    out_wav=seg_wav,
                    cache_root=cache_root,
                    ref_audio_path=seg.get("ref_audio_path"),
                    ref_text=seg.get("ref_text"),
                    speed=seg_speed,
                    lang=seg_lang,
                )
                try:
                    _shutil.copy2(seg_wav, cached_wav)
                    cached_meta_p.write_text(
                        json.dumps({"engine": tts_info.get("engine"), "voice": tts_info.get("voice")}, ensure_ascii=False),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
                cache_misses += 1
            dur_s = _probe_video_duration(seg_wav)
            chunk_files.append(seg_wav)
            display_parts.append(seg_display)
            segments_meta.append(
                {
                    "index": idx,
                    "type": "speech",
                    "speaker": speaker,
                    "engine": tts_info.get("engine"),
                    "voice": tts_info.get("voice"),
                    "lang": seg_lang,
                    "start_s": round(cursor_s, 3),
                    "end_s": round(cursor_s + dur_s, 3),
                    "display_script": seg_display,
                }
            )
            cursor_s += dur_s
            pause_after = float(seg.get("pause_after_s", 0.0) or 0.0)
            if pause_after > 0.02:
                pause_wav = tmp_dir / f"seg_{idx:03d}_gap.wav"
                subprocess.run(
                    [
                        "ffmpeg",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        "anullsrc=r=48000:cl=mono",
                        "-t",
                        f"{pause_after:.3f}",
                        "-c:a",
                        "pcm_s16le",
                        str(pause_wav),
                    ],
                    capture_output=True,
                    check=True,
                )
                chunk_files.append(pause_wav)
                cursor_s += pause_after

        if not chunk_files:
            raise ValueError("No valid speech or clip_pause entries found in `segments`.")
        concat_txt = tmp_dir / "concat.txt"
        concat_txt.write_text(
            "\n".join(f"file '{p.as_posix()}'" for p in chunk_files), encoding="utf-8"
        )
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_txt),
                "-ar",
                "48000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(out_wav),
            ],
            capture_output=True,
            check=True,
        )
    finally:
        import shutil

        shutil.rmtree(tmp_dir, ignore_errors=True)
    return {
        "ok": True,
        "path": str(out_wav),
        "total_duration_s": round(cursor_s, 3),
        "display_script": " ".join(display_parts),
        "segments_meta": segments_meta,
        "seg_cache_hits": cache_hits,
        "seg_cache_misses": cache_misses,
    }


def make_audio_preview_mp3(
    in_wav: Path,
    out_mp3: Path,
    max_s: float = 15.0,
    max_bytes: int = 150 * 1024,
    start_s: float = 0.0,
) -> tuple[Path, int]:
    """Encode a compact <= 15s MP3 preview under 150 KiB (optional start_s offset) for MCP AudioContent."""
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    seek_args = ["-ss", f"{max(0.0, float(start_s or 0.0)):.3f}"] if float(start_s or 0.0) > 0.0 else []
    for bitrate in ("64k", "48k", "32k"):
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                *seek_args,
                "-i",
                str(in_wav),
                "-t",
                f"{max(1.0, min(15.0, max_s)):.2f}",
                "-ac",
                "1",
                "-ar",
                "24000",
                "-b:a",
                bitrate,
                str(out_mp3),
            ],
            capture_output=True,
            check=True,
        )
        size = out_mp3.stat().st_size
        if size <= max_bytes:
            return out_mp3, size
    return out_mp3, out_mp3.stat().st_size


def _norm_match_token(tok: str) -> str:
    """Fold Vietnamese diacritics & strip punctuation for script-to-Whisper sequence matching."""
    cleaned = re.sub(r"[^\w]", "", str(tok or ""))
    return _norm_voice_key(cleaned)


def _merge_standalone_punctuation_tokens(tokens: list[str]) -> list[str]:
    """Attach standalone punctuation tokens (e.g. '—', '–', '-', ':', ';', '…') onto the preceding word
    so punctuation never steals spoken Whisper timing or drifts manual caption page counts."""
    merged: list[str] = []
    pending_prefix = ""
    for raw in tokens:
        tok = str(raw or "").strip()
        if not tok:
            continue
        is_punct_only = not bool(re.search(r"[\w]", tok))
        if is_punct_only:
            if merged:
                if tok in ("—", "–", "-", "/"):
                    merged[-1] = f"{merged[-1]} {tok}"
                else:
                    merged[-1] = f"{merged[-1]}{tok}"
            else:
                pending_prefix = f"{pending_prefix}{tok}" if not pending_prefix else f"{pending_prefix} {tok}"
            continue
        if pending_prefix:
            tok = f"{pending_prefix} {tok}"
            pending_prefix = ""
        merged.append(tok)
    return merged


def reconcile_words_with_script(
    whisper_words: list[dict[str, Any]], original_script: str
) -> tuple[list[dict[str, Any]], bool]:
    """Preserve Whisper word timestamps while restoring exact spelling/diacritics from original_script."""
    script_tokens = _merge_standalone_punctuation_tokens(
        [t for t in str(original_script or "").strip().split() if t]
    )
    if not whisper_words or not script_tokens:
        return whisper_words, False
    norm_w = [_norm_match_token(str(w.get("word") or "")) for w in whisper_words]
    norm_s = [_norm_match_token(t) for t in script_tokens]
    matcher = difflib.SequenceMatcher(None, norm_w, norm_s, autojunk=False)
    if matcher.ratio() < 0.45:
        return whisper_words, False

    reconciled: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for wi, si in zip(range(i1, i2), range(j1, j2), strict=False):
                orig = whisper_words[wi]
                entry: dict[str, Any] = {
                    "word": script_tokens[si],
                    "start": round(float(orig.get("start", 0.0)), 3),
                    "end": round(max(float(orig.get("start", 0.0)) + 0.04, float(orig.get("end", 0.0))), 3),
                    "prob": round(float(orig.get("prob", 1.0)), 3),
                }
                if orig.get("speaker"):
                    entry["speaker"] = orig["speaker"]
                reconciled.append(entry)
        elif tag == "replace":
            s_slice = script_tokens[j1:j2]
            t0 = float(whisper_words[i1].get("start", 0.0))
            raw_t1 = float(whisper_words[i2 - 1].get("end", t0 + 0.1))
            t1 = max(raw_t1, t0 + 0.08 * len(s_slice))
            weights = [max(1, len(_norm_match_token(t))) for t in s_slice]
            total_w = float(sum(weights))
            sp_label = whisper_words[i1].get("speaker")
            cursor = t0
            for idx_s, (tok, wt) in enumerate(zip(s_slice, weights, strict=False)):
                seg_d = (t1 - t0) * (wt / total_w)
                we = t1 if idx_s == len(s_slice) - 1 else max(cursor + 0.06, min(t1, cursor + seg_d))
                entry = {
                    "word": tok,
                    "start": round(cursor, 3),
                    "end": round(max(cursor + 0.06, we), 3),
                    "prob": 0.99,
                }
                if sp_label:
                    entry["speaker"] = sp_label
                reconciled.append(entry)
                cursor = float(entry["end"])
        elif tag == "insert":
            s_slice = script_tokens[j1:j2]
            prev_end = float(reconciled[-1]["end"]) if reconciled else 0.0
            if i1 < len(whisper_words):
                next_start = float(whisper_words[i1].get("start", prev_end + 0.25 * len(s_slice)))
            else:
                next_start = prev_end + 0.25 * len(s_slice)
            span_end = max(next_start, prev_end + 0.08 * len(s_slice))
            sp_label = reconciled[-1].get("speaker") if reconciled else (
                whisper_words[i1].get("speaker") if i1 < len(whisper_words) else None
            )
            step = max(0.06, (span_end - prev_end) / max(1, len(s_slice)))
            cursor = prev_end
            for idx_s, tok in enumerate(s_slice):
                we = span_end if idx_s == len(s_slice) - 1 else cursor + step
                entry = {
                    "word": tok,
                    "start": round(cursor, 3),
                    "end": round(max(cursor + 0.06, we), 3),
                    "prob": 0.95,
                }
                if sp_label:
                    entry["speaker"] = sp_label
                reconciled.append(entry)
                cursor = float(entry["end"])
        # tag == "delete": drop hallucinated Whisper tokens
    return reconciled, True


def enhance_dialogue(in_wav: Path, out_wav: Path) -> Path:
    """Apply transparent documentary vocal leveling via Pedalboard (preserves natural warmth & LRA)."""
    import soundfile as sf
    from pedalboard import Compressor, HighpassFilter, Limiter, Pedalboard

    audio, sr = sf.read(str(in_wav), dtype="float32")
    board = Pedalboard(
        [
            HighpassFilter(cutoff_frequency_hz=75.0),
            Compressor(threshold_db=-16.0, ratio=1.6, attack_ms=20.0, release_ms=160.0),
            Limiter(threshold_db=-1.5),
        ]
    )
    if audio.ndim == 1:
        processed = board(audio.reshape(1, -1), sr)[0]
    else:
        processed = board(audio.T, sr).T
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), processed, sr)
    return out_wav


def _detect_speech_bounds_rms(
    audio_16k: Any,
    slice_s0: float,
    fallback_s0: float,
    fallback_s1: float,
) -> tuple[float, float]:
    """Torch-free RMS envelope detector returning active speech [start_s, end_s] inside a 16kHz slice."""
    win = 320  # 20ms @ 16kHz
    try:
        import numpy as np

        arr = np.asarray(audio_16k, dtype=np.float32)
        if arr.size < win:
            return fallback_s0, fallback_s1
        n_win = arr.size // win
        if n_win < 2:
            return fallback_s0, fallback_s1
        frames = arr[: n_win * win].reshape(n_win, win)
        rms_vals = np.sqrt(np.mean(frames * frames, axis=1)).tolist()
    except ImportError:
        import math

        seq = list(audio_16k)
        if len(seq) < win:
            return fallback_s0, fallback_s1
        n_win = len(seq) // win
        if n_win < 2:
            return fallback_s0, fallback_s1
        rms_vals = [
            math.sqrt(sum(v * v for v in seq[i * win : (i + 1) * win]) / win)
            for i in range(n_win)
        ]

    peak = max(rms_vals) if rms_vals else 0.0
    if peak < 1e-4:
        return fallback_s0, fallback_s1
    thresh = max(0.008, peak * 0.08)
    active = [i for i, v in enumerate(rms_vals) if v >= thresh]
    if not active:
        return fallback_s0, fallback_s1
    sp_start = slice_s0 + max(0.0, (active[0] * 0.02) - 0.03)
    sp_end = slice_s0 + ((active[-1] + 1) * 0.02) + 0.03
    clamped_s0 = max(fallback_s0, min(fallback_s1 - 0.04, sp_start))
    clamped_s1 = max(clamped_s0 + 0.04, min(fallback_s1, sp_end))
    return round(clamped_s0, 3), round(clamped_s1, 3)


def _distribute_tokens_with_pauses(
    tokens: list[str],
    s0: float,
    s1: float,
    speaker: str | None = None,
    segment_index: int | None = None,
    prob: float = 0.92,
) -> list[dict[str, Any]]:
    """Distribute tokens across active speech [s0, s1] with natural punctuation pause weights."""
    clean_tokens = _merge_standalone_punctuation_tokens([t for t in tokens if t])
    if not clean_tokens:
        return []
    start = float(s0)
    end = max(start + 0.04, float(s1))
    span = end - start
    weights: list[float] = []
    for tok in clean_tokens:
        base = float(max(1, len(_norm_match_token(tok))))
        stripped = tok.strip()
        if stripped.endswith((".", "!", "?", "…")):
            base += 3.0
        elif stripped.endswith((",", ";", ":", "—", "–")):
            base += 1.8
        weights.append(base)
    total_w = float(sum(weights))
    cursor = start
    out: list[dict[str, Any]] = []
    for idx_t, (tok, wt) in enumerate(zip(clean_tokens, weights, strict=False)):
        step = span * (wt / total_w)
        we = end if idx_t == len(clean_tokens) - 1 else min(end, cursor + max(0.02, step))
        ws = min(cursor, max(start, we - 0.02))
        entry: dict[str, Any] = {
            "word": tok,
            "start": round(ws, 3),
            "end": round(max(ws + 0.02 if end - start >= 0.02 else end, we), 3),
            "prob": prob,
        }
        if speaker:
            entry["speaker"] = speaker
        if segment_index is not None:
            entry["segment_index"] = int(segment_index)
        out.append(entry)
        cursor = float(entry["end"])
    return out


def _check_segment_word_timing_health(
    words: list[dict[str, Any]],
    expected_tokens: list[str],
    speech_s0: float,
    speech_s1: float,
) -> tuple[bool, list[str]]:
    """Detect Whisper opening-skip, under-coverage, or unnatural word cramming (>7.0 words/s)."""
    reasons: list[str] = []
    speech_span = max(0.0, float(speech_s1) - float(speech_s0))
    if not words:
        return False, ["empty_words"]
    first_start = float(words[0].get("start", speech_s0))
    last_end = float(words[-1].get("end", speech_s1))
    if speech_span >= 1.5 and (first_start - speech_s0) > 0.85:
        reasons.append(f"opening_lag:{first_start - speech_s0:.2f}s")
    if len(expected_tokens) >= 6 and speech_span >= 2.0:
        coverage = (last_end - first_start) / max(0.1, speech_span)
        if coverage < 0.52:
            reasons.append(f"short_coverage:{coverage:.2f}")
    if len(words) >= 6:
        for i in range(0, len(words) - 5):
            win_s = float(words[i].get("start", 0.0))
            win_e = float(words[i + 5].get("end", win_s))
            win_dur = max(0.05, win_e - win_s)
            wps = 6.0 / win_dur
            if wps > 7.0:
                reasons.append(f"compressed_burst:{wps:.1f}wps@{win_s:.2f}s")
                break
    return len(reasons) == 0, reasons


def _distribute_tokens_in_span(
    tokens: list[str],
    s0: float,
    s1: float,
    speaker: str | None = None,
    segment_index: int | None = None,
    prob: float = 0.9,
) -> list[dict[str, Any]]:
    """Distribute script tokens proportionally by char length strictly inside [s0, s1]."""
    clean_tokens = _merge_standalone_punctuation_tokens([t for t in tokens if t])
    if not clean_tokens:
        return []
    start = float(s0)
    end = max(start + 0.04, float(s1))
    span = end - start
    weights = [max(1, len(_norm_match_token(t))) for t in clean_tokens]
    total_w = float(sum(weights))
    cursor = start
    out: list[dict[str, Any]] = []
    for idx_t, (tok, wt) in enumerate(zip(clean_tokens, weights, strict=False)):
        step = span * (wt / total_w)
        we = end if idx_t == len(clean_tokens) - 1 else min(end, cursor + max(0.02, step))
        ws = min(cursor, max(start, we - 0.02))
        entry: dict[str, Any] = {
            "word": tok,
            "start": round(ws, 3),
            "end": round(max(ws + 0.02 if end - start >= 0.02 else end, we), 3),
            "prob": prob,
        }
        if speaker:
            entry["speaker"] = speaker
        if segment_index is not None:
            entry["segment_index"] = int(segment_index)
        out.append(entry)
        cursor = float(entry["end"])
    return out


def _clamp_and_distribute_segment_words(
    seg_words: list[dict[str, Any]],
    seg_display: str | None,
    s0: float,
    s1: float,
    speaker: str | None = None,
    segment_index: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Clamp per-segment words strictly into [s0, s1] and reconcile/fallback without bleed."""
    start = float(s0)
    end = max(start + 0.04, float(s1))
    clean_display = str(seg_display or "").strip()
    display_tokens = _merge_standalone_punctuation_tokens([tok for tok in clean_display.split() if tok])

    def _clamp_list(words_in: list[dict[str, Any]]) -> list[dict[str, Any]]:
        clamped: list[dict[str, Any]] = []
        n = len(words_in)
        prev_e = start
        for idx_w, w in enumerate(words_in):
            txt = str(w.get("word", "")).strip()
            if not txt:
                continue
            raw_ws = float(w.get("start", prev_e))
            raw_we = float(w.get("end", raw_ws + 0.06))
            max_ws = max(start, end - 0.02 * max(1, n - idx_w))
            ws = max(start, min(max_ws, raw_ws))
            if clamped and ws < prev_e - 0.02:
                ws = min(max_ws, max(start, prev_e - 0.02))
            we = max(ws + 0.02, min(end, raw_we))
            if we > end:
                we = end
            ws = min(ws, max(start, we - 0.02))
            entry: dict[str, Any] = {
                "word": txt,
                "start": round(ws, 3),
                "end": round(we, 3),
                "prob": round(float(w.get("prob", 0.9)), 3),
            }
            if speaker:
                entry["speaker"] = speaker
            elif w.get("speaker"):
                entry["speaker"] = str(w["speaker"])
            if segment_index is not None:
                entry["segment_index"] = int(segment_index)
            clamped.append(entry)
            prev_e = float(entry["end"])
        return clamped

    if clean_display:
        if not seg_words:
            return _distribute_tokens_in_span(display_tokens, start, end, speaker, segment_index), True
        pre_clamped = _clamp_list(seg_words)
        rec_words, ok = reconcile_words_with_script(pre_clamped, clean_display)
        if ok:
            return _clamp_list(rec_words), True
        if len(pre_clamped) < max(1, len(display_tokens) // 3):
            return _distribute_tokens_in_span(display_tokens, start, end, speaker, segment_index), True
        return pre_clamped, False

    return _clamp_list(seg_words), False


def align_whisper(
    wav_path: Path,
    out_json: Path,
    cache_dir: Path | None = None,
    model_size: str = "small",
    initial_prompt: str | None = None,
    segments_meta: list[dict[str, Any]] | None = None,
    reference_script: str | None = None,
) -> dict[str, Any]:
    """Extract word-level timestamps using CTranslate2 faster-whisper (100% Torch-Free)."""
    import numpy as np
    import soundfile as sf
    from faster_whisper import WhisperModel

    # Decode via FFmpeg -> 16kHz mono PCM to support any audio/video container (.wav/.mp3/.mp4).
    tmp_16k = out_json.parent / f"_{wav_path.stem}.16k.wav"
    out_json.parent.mkdir(parents=True, exist_ok=True)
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
            str(tmp_16k),
        ],
        capture_output=True,
        check=True,
    )
    audio_arr, _ = sf.read(str(tmp_16k), dtype="float32")
    tmp_16k.unlink(missing_ok=True)
    audio_16k = np.asarray(audio_arr, dtype=np.float32)

    phys_cores = max(1, min(4, os.cpu_count() or 4))
    os.environ.setdefault("OMP_NUM_THREADS", str(phys_cores))
    os.environ.setdefault("MKL_NUM_THREADS", str(phys_cores))
    kwargs: dict[str, Any] = {"device": "cpu", "compute_type": "int8", "cpu_threads": phys_cores}
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        kwargs["download_root"] = str(cache_dir)
    w_key = (model_size, str(cache_dir or ""))
    if w_key not in _WHISPER_CACHE:
        _WHISPER_CACHE[w_key] = WhisperModel(model_size, **kwargs)
    model = _WHISPER_CACHE[w_key]
    speech_spans = [
        s for s in (segments_meta or []) if isinstance(s, dict) and s.get("type") == "speech"
    ]

    def _find_speaker(t_mid: float) -> str | None:
        for sp in speech_spans:
            if float(sp.get("start_s", 0.0)) - 0.15 <= t_mid <= float(sp.get("end_s", 0.0)) + 0.15:
                return str(sp.get("speaker") or "") or None
        return None

    def _collect_words(segs_iter: Any, offset_s: float = 0.0) -> tuple[list[dict[str, Any]], list[str]]:
        collected_words: list[dict[str, Any]] = []
        text_parts: list[str] = []
        for seg in segs_iter:
            text_parts.append(seg.text.strip())
            for w in seg.words or []:
                ws = round(float(w.start) + offset_s, 3)
                we = round(float(w.end) + offset_s, 3)
                entry: dict[str, Any] = {
                    "word": w.word.strip(),
                    "start": ws,
                    "end": we,
                    "prob": round(float(w.probability), 3),
                }
                if speech_spans and offset_s == 0.0:
                    sp_label = _find_speaker((ws + we) * 0.5)
                    if sp_label:
                        entry["speaker"] = sp_label
                collected_words.append(entry)
        return collected_words, text_parts

    audio_dur_s = len(audio_16k) / 16000.0
    valid_per_seg = bool(speech_spans) and all(
        isinstance(sp.get("start_s"), (int, float))
        and isinstance(sp.get("end_s"), (int, float))
        and float(sp["end_s"]) > float(sp["start_s"])
        for sp in speech_spans
    )

    if valid_per_seg:
        ordered_spans = sorted(speech_spans, key=lambda sp: float(sp["start_s"]))
        all_words: list[dict[str, Any]] = []
        all_text_parts: list[str] = []
        any_reconciled = False
        repaired_segments = 0
        detected_lang = "vi"
        pad_s = 0.04
        for idx_sp, sp in enumerate(ordered_spans):
            s0 = max(0.0, float(sp["start_s"]))
            s1 = min(audio_dur_s, float(sp["end_s"])) if audio_dur_s > 0 else float(sp["end_s"])
            if s1 <= s0:
                continue
            prev_end = float(ordered_spans[idx_sp - 1]["end_s"]) if idx_sp > 0 else 0.0
            next_start = float(ordered_spans[idx_sp + 1]["start_s"]) if idx_sp + 1 < len(ordered_spans) else audio_dur_s
            slice_s0 = max(0.0, max(prev_end, s0 - pad_s))
            slice_s1 = min(audio_dur_s, min(next_start, s1 + pad_s))
            i0 = max(0, int(round(slice_s0 * 16000)))
            i1 = min(len(audio_16k), max(i0 + 1, int(round(slice_s1 * 16000))))
            seg_slice = audio_16k[i0:i1]
            seg_display = str(sp.get("display_script") or sp.get("script") or "").strip()
            speaker_lbl = str(sp.get("speaker") or "") or None
            seg_idx = int(sp.get("index", idx_sp))
            sp_s0, sp_s1 = _detect_speech_bounds_rms(seg_slice, slice_s0, s0, s1)

            raw_lang = str(sp.get("lang") or "").strip().lower()
            seg_lang = raw_lang.split("-")[0] if raw_lang else ("vi" if sp.get("engine") == "vieneu" else None)

            # Avoid passing the full spoken sentence as initial_prompt (Whisper treats it as already-spoken
            # context and skips the first 1-3s of audio). Use VAD + condition_on_previous_text=False instead.
            seg_tx_kwargs: dict[str, Any] = {
                "word_timestamps": True,
                "vad_filter": True,
                "vad_parameters": {"min_silence_duration_ms": 350},
                "condition_on_previous_text": False,
            }
            if seg_lang and len(seg_lang) == 2:
                seg_tx_kwargs["language"] = seg_lang
            segs_it, seg_info = model.transcribe(seg_slice, **seg_tx_kwargs)
            seg_words, seg_parts = _collect_words(segs_it, offset_s=slice_s0)
            if idx_sp == 0 and getattr(seg_info, "language", None):
                detected_lang = str(seg_info.language)

            expected_tokens = [tok for tok in seg_display.split() if tok]
            locked_words, rec_ok = _clamp_and_distribute_segment_words(
                seg_words,
                seg_display or None,
                sp_s0,
                sp_s1,
                speaker=speaker_lbl,
                segment_index=seg_idx,
            )
            healthy, _health_reasons = _check_segment_word_timing_health(
                locked_words, expected_tokens, sp_s0, sp_s1
            )
            if not healthy:
                # Retry cleanly without VAD in case Silero clipped a soft opening syllable.
                retry_kwargs: dict[str, Any] = {
                    "word_timestamps": True,
                    "vad_filter": False,
                    "condition_on_previous_text": False,
                }
                if seg_lang and len(seg_lang) == 2:
                    retry_kwargs["language"] = seg_lang
                retry_it, retry_info = model.transcribe(seg_slice, **retry_kwargs)
                retry_words, retry_parts = _collect_words(retry_it, offset_s=slice_s0)
                if retry_words:
                    cand_words, cand_ok = _clamp_and_distribute_segment_words(
                        retry_words,
                        seg_display or None,
                        sp_s0,
                        sp_s1,
                        speaker=speaker_lbl,
                        segment_index=seg_idx,
                    )
                    cand_healthy, _ = _check_segment_word_timing_health(
                        cand_words, expected_tokens, sp_s0, sp_s1
                    )
                    if cand_healthy or len(retry_words) > len(seg_words):
                        locked_words, rec_ok = cand_words, cand_ok
                        seg_parts = retry_parts
                        healthy = cand_healthy
                        if idx_sp == 0 and getattr(retry_info, "language", None):
                            detected_lang = str(retry_info.language)
            if not healthy and expected_tokens:
                # Final deterministic RMS-anchored repair: guarantees 0% opening skip & 0% word cramming.
                locked_words = _distribute_tokens_with_pauses(
                    expected_tokens, sp_s0, sp_s1, speaker=speaker_lbl, segment_index=seg_idx
                )
                rec_ok = True
                repaired_segments += 1

            any_reconciled = any_reconciled or rec_ok
            all_words.extend(locked_words)
            all_text_parts.append(seg_display if (rec_ok and seg_display) else " ".join(seg_parts))

        payload: dict[str, Any] = {
            "language": detected_lang,
            "text": " ".join(p for p in all_text_parts if p).strip() or (reference_script or "").strip(),
            "words": all_words,
            "script_reconciled": any_reconciled,
            "alignment_mode": "per_segment",
            "repaired_segments": repaired_segments,
            "segments_meta": segments_meta,
        }
        out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload

    tx_kwargs: dict[str, Any] = {"word_timestamps": True}
    if initial_prompt and initial_prompt.strip():
        tx_kwargs["initial_prompt"] = initial_prompt.strip()[:200]
        tx_kwargs["condition_on_previous_text"] = False
    segments, info = model.transcribe(audio_16k, **tx_kwargs)
    words, full_text_parts = _collect_words(segments)

    # Skip-guard fallback: retry cleanly without initial_prompt if Whisper treated the prompt
    # as already-spoken context and skipped opening narration.
    if (
        "initial_prompt" in tx_kwargs
        and audio_dur_s >= 6.0
        and (not words or words[0]["start"] > 4.0 or len(words) < audio_dur_s * 0.9)
    ):
        retry_segments, retry_info = model.transcribe(audio_16k, word_timestamps=True)
        retry_words, retry_parts = _collect_words(retry_segments)
        if len(retry_words) > len(words):
            words, full_text_parts, info = retry_words, retry_parts, retry_info
    script_reconciled = False
    if reference_script and reference_script.strip():
        words, script_reconciled = reconcile_words_with_script(words, reference_script)
    payload = {
        "language": info.language,
        "text": reference_script.strip() if script_reconciled and reference_script else " ".join(full_text_parts),
        "words": words,
        "script_reconciled": script_reconciled,
        "alignment_mode": "full_track",
    }
    if speech_spans:
        payload["segments_meta"] = segments_meta
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def compute_rhythmic_clarity(
    energy_arr: Any, beats: list[float], duration_s: float
) -> tuple[float, bool]:
    """Score rhythmic pulse clarity (0..1) and flag flat ambient drones lacking a clear beat."""
    import numpy as np

    arr = np.asarray(energy_arr, dtype="float32")
    dur = max(1.0, float(duration_s or 1.0))
    if arr.size < 4:
        return 0.0, True

    flux = np.maximum(0.0, np.diff(arr, prepend=arr[0]))
    med_flux = float(np.median(flux))
    p95_flux = float(np.percentile(flux, 95))
    rms_mean = float(np.mean(arr)) + 1e-6
    crest_ratio = (p95_flux - med_flux) / rms_mean
    transient_score = min(1.0, max(0.0, crest_ratio / 0.85))

    if len(beats) >= 6:
        diffs = np.diff(np.asarray(beats, dtype="float32"))
        mean_d = float(np.mean(diffs))
        regularity = max(0.0, 1.0 - min(1.0, float(np.std(diffs)) / (mean_d + 1e-6)))
    else:
        regularity = 0.0

    density = min(1.0, (len(beats) / dur) / 1.2)
    clarity = round(float(0.45 * transient_score + 0.35 * regularity + 0.20 * density), 3)
    drone_warning = (clarity < 0.28) or (len(beats) < max(4, int(dur * 0.35)))
    return clarity, drone_warning


def compute_music_descriptors(
    samples: Any, sr: int, energy_arr: Any, bpm: float, center_s: float = 0.0
) -> dict[str, Any]:
    """Compute acoustic mood descriptors (spectral brightness, tempo feel, dynamic range, RMS dB)."""
    import numpy as np

    sig = np.asarray(samples, dtype="float32")
    arr = np.asarray(energy_arr, dtype="float32")
    safe_sr = max(1, int(sr))
    rms_total = float(np.sqrt(np.mean(sig * sig))) if sig.size > 0 else 0.0
    estimated_rms_db = round(float(20.0 * math.log10(max(rms_total, 1e-5))), 1)

    max_len = min(sig.size, safe_sr * 30)
    if sig.size > max_len > 0:
        start_idx = max(0, min(sig.size - max_len, int(round(center_s * safe_sr))))
        slice_sig = sig[start_idx : start_idx + max_len]
    else:
        slice_sig = sig

    frame_len = 2048
    hop = 1024
    centroid_hz = 0.0
    if slice_sig.size >= frame_len:
        win = np.hanning(frame_len).astype("float32")
        freqs = np.fft.rfftfreq(frame_len, d=1.0 / safe_sr)
        num = 0.0
        den = 0.0
        for pos in range(0, min(slice_sig.size - frame_len + 1, frame_len * 200), hop * 4):
            mag = np.abs(np.fft.rfft(slice_sig[pos : pos + frame_len] * win))
            s_mag = float(np.sum(mag))
            if s_mag > 1e-6:
                num += float(np.sum(freqs * mag))
                den += s_mag
        if den > 1e-6:
            centroid_hz = num / den
    elif slice_sig.size > 64:
        win = np.hanning(slice_sig.size).astype("float32")
        mag = np.abs(np.fft.rfft(slice_sig * win))
        freqs = np.fft.rfftfreq(slice_sig.size, d=1.0 / safe_sr)
        den = float(np.sum(mag))
        if den > 1e-6:
            centroid_hz = float(np.sum(freqs * mag)) / den

    centroid_rounded = round(float(centroid_hz), 1)
    if centroid_rounded < 1100.0:
        brightness = "dark"
    elif centroid_rounded <= 2200.0:
        brightness = "warm"
    else:
        brightness = "bright"

    if bpm <= 0.0 or bpm < 65.0:
        tempo_feel = "ambient"
    elif bpm < 90.0:
        tempo_feel = "slow"
    elif bpm < 119.0:
        tempo_feel = "medium"
    else:
        tempo_feel = "driving"

    active = arr[arr > 1e-4]
    if active.size >= 4:
        p95 = float(np.percentile(active, 95))
        p20 = float(np.percentile(active, 20))
        dyn_db = round(float(20.0 * math.log10(p95 / max(p20, 1e-5))), 1)
    else:
        dyn_db = 0.0

    return {
        "spectral_centroid_hz": centroid_rounded,
        "spectral_brightness": brightness,
        "tempo_feel": tempo_feel,
        "dynamic_range_db": dyn_db,
        "estimated_rms_db": estimated_rms_db,
    }


def detect_beats_and_drops(
    wav_path: Path, out_json: Path, target_duration_s: float | None = None
) -> dict[str, Any]:
    """Detect beats, onsets, DROPs, energy_profile, vocal mid-band warning, and best_start_s."""
    import aubio
    import numpy as np
    import soundfile as sf
    from scipy.signal import butter, find_peaks, sosfilt

    tmp_dec: Path | None = None
    try:
        samples, sr = sf.read(str(wav_path), dtype="float32")
    except Exception:
        tmp_dec = out_json.parent / f"_{wav_path.stem}_beats.wav"
        out_json.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(wav_path),
                "-ar",
                "44100",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(tmp_dec),
            ],
            capture_output=True,
            check=True,
        )
        samples, sr = sf.read(str(tmp_dec), dtype="float32")
    finally:
        if tmp_dec is not None:
            tmp_dec.unlink(missing_ok=True)

    if samples.ndim > 1:
        samples = np.mean(samples, axis=1).astype("float32")
    duration_s = len(samples) / max(1, int(sr))

    win_s = 1024
    hop_s = 512
    tempo_det = aubio.tempo("default", win_s, hop_s, int(sr))
    onset_det = aubio.onset("energy", win_s, hop_s, int(sr))

    beats: list[float] = []
    onsets: list[float] = []
    energy_curve: list[float] = []
    for start in range(0, len(samples) - hop_s, hop_s):
        frame = samples[start : start + hop_s]
        if tempo_det(frame):
            beats.append(round(float(tempo_det.get_last_s()), 3))
        if onset_det(frame):
            onsets.append(round(float(onset_det.get_last_s()), 3))
        energy_curve.append(float(np.sqrt(np.mean(frame * frame))))

    energy_arr = np.asarray(energy_curve, dtype="float32")
    drops: list[float] = []
    if len(energy_arr) > 4:
        flux = np.maximum(0.0, np.diff(energy_arr, prepend=energy_arr[0]))
        thresh = float(np.mean(flux) + 2.0 * np.std(flux))
        peaks, _ = find_peaks(
            flux, height=max(thresh, 1e-4), distance=max(1, int(sr / hop_s * 1.5))
        )
        drops = [round(float(p * hop_s / sr), 3) for p in peaks]

    # Segmented 5s energy profile (capped at 36 buckets for compact MCP responses)
    hop_dur = hop_s / max(1, int(sr))
    bucket_s = max(5.0, duration_s / 36.0) if duration_s > 0 else 5.0
    energy_profile: list[dict[str, float]] = []
    t_cur = 0.0
    while t_cur < duration_s and len(energy_profile) < 36:
        t_end = min(duration_s, t_cur + bucket_s)
        i0 = int(t_cur / hop_dur)
        i1 = min(len(energy_arr), max(i0 + 1, int(t_end / hop_dur)))
        rms = float(np.mean(energy_arr[i0:i1])) if len(energy_arr) else 0.0
        rms_db = round(float(20.0 * np.log10(max(rms, 1e-5))), 1)
        energy_profile.append(
            {"start_s": round(t_cur, 1), "end_s": round(t_end, 1), "rms_db": rms_db}
        )
        t_cur = t_end

    # Vocal mid-band (300-3400 Hz) energy check to warn against tracks clashing with narration
    vocal_ratio = 0.0
    if len(samples) > 1024 and sr > 8000:
        try:
            sos = butter(4, [300.0, 3400.0], btype="bandpass", fs=float(sr), output="sos")
            mid = sosfilt(sos, samples[: min(len(samples), int(sr * 60))])
            total_rms = float(np.sqrt(np.mean(samples[: len(mid)] ** 2))) + 1e-6
            mid_rms = float(np.sqrt(np.mean(mid**2)))
            vocal_ratio = round(min(1.0, mid_rms / total_rms), 3)
        except Exception:
            vocal_ratio = 0.0
    vocal_warning = vocal_ratio >= 0.72

    rhythmic_clarity, drone_warning = compute_rhythmic_clarity(energy_arr, beats, duration_s)

    # Suggest best_start_s matching target_duration_s in the highest-energy window
    win_dur = float(target_duration_s or min(45.0, max(5.0, duration_s * 0.6)))
    best_start_s = 0.0
    if duration_s > win_dur + 2.0 and len(energy_arr) > 10:
        win_hops = max(1, int(round(win_dur / hop_dur)))
        kernel = np.ones(win_hops, dtype="float32") / win_hops
        smoothed = np.convolve(energy_arr, kernel, mode="valid")
        best_idx = int(np.argmax(smoothed))
        raw_start = best_idx * hop_dur
        anchors = beats if beats else onsets
        if anchors:
            nearest = min(anchors, key=lambda b: abs(b - raw_start))
            best_start_s = round(max(0.0, nearest), 2) if abs(nearest - raw_start) <= 2.5 else round(raw_start, 2)
        else:
            best_start_s = round(raw_start, 2)

    bpm = round(float(tempo_det.get_bpm()), 1) if beats else 0.0
    descriptors = compute_music_descriptors(samples, int(sr), energy_arr, bpm, center_s=best_start_s)
    payload = {
        "duration_s": round(duration_s, 3),
        "bpm": bpm,
        "beats": beats[:200],
        "onsets": onsets[:200],
        "drops": drops[:20],
        "energy_profile": energy_profile,
        "vocal_midband_ratio": vocal_ratio,
        "vocal_warning": vocal_warning,
        "rhythmic_clarity": rhythmic_clarity,
        "drone_warning": drone_warning,
        "best_start_s": best_start_s,
        **descriptors,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


CINEMA_SFX_ARCHETYPES: tuple[str, ...] = (
    "whoosh_air",
    "whoosh_deep",
    "sub_drop",
    "riser_tension",
    "tactile_tick",
    "mechanical_slide",
    "sonar_ping",
    "bubble_fizz",
    "paper_flick",
    "shimmer_reveal",
)

_SFX_ALIASES: dict[str, str] = {
    "whoosh": "whoosh_air",
    "swell": "whoosh_air",
    "sweep": "whoosh_air",
    "wind": "whoosh_deep",
    "wind_swell": "whoosh_deep",
    "sub_hit": "sub_drop",
    "boom": "sub_drop",
    "impact": "sub_drop",
    "thud": "sub_drop",
    "hit": "sub_drop",
    "drop": "sub_drop",
    "click": "tactile_tick",
    "tick": "tactile_tick",
    "clock": "tactile_tick",
    "clock_tick": "tactile_tick",
    "riser": "riser_tension",
    "tension": "riser_tension",
    "slide": "mechanical_slide",
    "swipe": "mechanical_slide",
    "lock": "mechanical_slide",
    "ping": "sonar_ping",
    "radar": "sonar_ping",
    "sonar": "sonar_ping",
    "page": "paper_flick",
    "paper": "paper_flick",
    "flick": "paper_flick",
    "shimmer": "shimmer_reveal",
    "chime": "shimmer_reveal",
    "bell": "shimmer_reveal",
    "sparkle": "shimmer_reveal",
    "reveal": "shimmer_reveal",
}

_KNOWN_SFX_KINDS: frozenset[str] = frozenset(
    (*CINEMA_SFX_ARCHETYPES, "pop", "room_tone")
)


def resolve_synth_sfx_kind(kind: str) -> tuple[str, bool]:
    """Resolve a procedural SFX kind or common synonym to a known archetype.

    Returns ``(resolved_kind, matched)`` so callers can warn on unknown names
    instead of silently blasting raw white noise.
    """
    raw = str(kind or "whoosh_air").strip().lower()
    mapped = _SFX_ALIASES.get(raw, raw)
    return mapped, (mapped in _KNOWN_SFX_KINDS)

_SFX_DEFAULT_DUR: dict[str, float] = {
    "whoosh_air": 0.45,
    "whoosh_deep": 0.75,
    "sub_drop": 0.9,
    "riser_tension": 1.6,
    "tactile_tick": 0.045,
    "mechanical_slide": 0.55,
    "sonar_ping": 1.2,
    "bubble_fizz": 0.8,
    "paper_flick": 0.18,
    "shimmer_reveal": 0.95,
    "pop": 0.14,
    "room_tone": 2.0,
}


def synth_sfx(
    kind: str,
    out_wav: Path,
    sr: int = 48000,
    *,
    duration_s: float | None = None,
    pitch_scale: float = 1.0,
    brightness: float = 0.5,
    seed: int | None = None,
    reverb: float = 0.15,
) -> Path:
    """Synthesize deterministic cinema procedural SFX using numpy + scipy.signal (100% Torch-Free)."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import butter, fftconvolve, sosfilt

    raw_kind = str(kind or "whoosh_air").strip().lower()
    sfx_kind = _SFX_ALIASES.get(raw_kind, raw_kind)
    p_scale = max(0.5, min(2.0, float(pitch_scale or 1.0)))
    bright = max(0.0, min(1.0, float(brightness if brightness is not None else 0.5)))
    rev_amt = max(0.0, min(1.0, float(reverb if reverb is not None else 0.15)))
    default_d = _SFX_DEFAULT_DUR.get(sfx_kind, 0.45)
    dur = max(0.03, min(10.0, float(duration_s if duration_s is not None else default_d)))
    rng = np.random.default_rng(42 if seed is None else int(seed))
    n = max(64, int(round(sr * dur)))
    t = np.linspace(0.0, dur, n, endpoint=False)
    nyq = 0.5 * sr

    def _safe_sos(cutoff: float | list[float], btype: str = "low", order: int = 2) -> Any:
        if isinstance(cutoff, list):
            lo = max(25.0, min(nyq * 0.85, float(cutoff[0])))
            hi = max(lo + 40.0, min(nyq * 0.94, float(cutoff[1])))
            return butter(order, [lo, hi], btype="bandpass", fs=float(sr), output="sos")
        return butter(order, max(25.0, min(nyq * 0.94, float(cutoff))), btype=btype, fs=float(sr), output="sos")

    def _sweep_bandpass(noise_arr: Any, f_lo_arr: Any, f_hi_arr: Any, chunk: int = 512) -> Any:
        out_arr = np.zeros_like(noise_arr)
        for i in range(0, len(noise_arr), chunk):
            j = min(len(noise_arr), i + chunk)
            mid = (i + j) // 2
            sos = _safe_sos([float(f_lo_arr[mid]), float(f_hi_arr[mid])], "bandpass", order=2)
            out_arr[i:j] = sosfilt(sos, noise_arr[i:j])
        return out_arr

    if sfx_kind == "whoosh_air":
        noise = rng.normal(0.0, 1.0, n)
        bell = np.sin(np.pi * (t / dur)) ** 1.35
        b_mult = 0.7 + 0.9 * bright
        center = (240.0 + 2350.0 * (np.sin(np.pi * (t / dur)) ** 1.6)) * p_scale * b_mult
        wave = _sweep_bandpass(noise, center * 0.55, center * 1.45) * bell
    elif sfx_kind == "whoosh_deep":
        noise = rng.normal(0.0, 1.0, n)
        bell = np.sin(np.pi * (t / dur)) ** 1.6
        center = (110.0 + 720.0 * (np.sin(np.pi * (t / dur)) ** 2.0)) * p_scale * (0.7 + 0.6 * bright)
        air = _sweep_bandpass(noise, center * 0.45, center * 1.35)
        sub_f = (72.0 + 38.0 * np.sin(np.pi * (t / dur))) * p_scale
        sub = np.sin(2.0 * np.pi * np.cumsum(sub_f) / sr) * 0.45
        wave = (air * 0.8 + sub) * bell
    elif sfx_kind == "sub_drop":
        freq = (145.0 * np.exp(-t * 5.2 / max(0.3, dur)) + 32.0) * p_scale
        sub = np.sin(2.0 * np.pi * np.cumsum(freq) / sr) * np.exp(-t * (3.6 / max(0.3, dur)))
        tr_n = min(n, max(16, int(sr * 0.008)))
        transient = np.zeros(n, dtype="float64")
        t_tr = np.linspace(0.0, 1.0, tr_n, endpoint=False)
        transient[:tr_n] = rng.normal(0.0, 0.7, tr_n) * np.exp(-t_tr * 6.0)
        transient = sosfilt(_safe_sos(900.0 + 2200.0 * bright, "low"), transient)
        wave = np.tanh((sub + transient * 0.55) * 1.35)
    elif sfx_kind == "riser_tension":
        u = t / dur
        f0, f1 = 75.0 * p_scale, (1500.0 + 1300.0 * bright) * p_scale
        inst_f = f0 * ((f1 / f0) ** (u ** 1.25))
        ph = 2.0 * np.pi * np.cumsum(inst_f) / sr
        osc = np.sin(ph) * 0.65 + np.sin(2.0 * ph) * 0.25 + np.sin(1.5 * ph) * 0.2
        noise = rng.normal(0.0, 1.0, n)
        c_arr = (180.0 + 4200.0 * (u ** 2.0)) * p_scale
        hiss = _sweep_bandpass(noise, c_arr * 0.5, c_arr * 1.4)
        env = (u ** 1.85) * np.minimum(1.0, (dur - t) / min(0.04, dur * 0.1))
        wave = ((1.0 - 0.55 * u) * osc + 0.65 * u * hiss) * env
    elif sfx_kind == "tactile_tick":
        body = np.sin(2.0 * np.pi * (950.0 * p_scale) * t) * np.exp(-t * 165.0)
        click_n = rng.normal(0.0, 1.0, n) * np.exp(-t * 240.0)
        click_n = sosfilt(_safe_sos([1200.0 * p_scale, (3600.0 + 2200.0 * bright) * p_scale], "bandpass"), click_n)
        wave = body * 0.65 + click_n * 0.85
    elif sfx_kind == "mechanical_slide":
        u = t / dur
        noise = rng.normal(0.0, 1.0, n)
        f_slide = (420.0 + 1850.0 * u) * p_scale * (0.75 + 0.5 * bright)
        scrape = _sweep_bandpass(noise, f_slide * 0.6, f_slide * 1.4) * np.sin(np.pi * u) ** 0.85
        latch = np.zeros(n, dtype="float64")
        latch_idx = int(n * 0.82)
        if latch_idx < n - 8:
            tl = t[: n - latch_idx]
            latch[latch_idx:] = (
                np.sin(2.0 * np.pi * 680.0 * p_scale * tl) * np.exp(-tl * 95.0) * 0.8
                + rng.normal(0.0, 0.35, len(tl)) * np.exp(-tl * 160.0)
            )
        wave = scrape * 0.75 + latch * 0.65
    elif sfx_kind == "sonar_ping":
        f_base = 1320.0 * p_scale
        attack = np.minimum(1.0, t / 0.008)
        decay = np.exp(-t * (3.1 / max(0.4, dur)))
        wave = (
            np.sin(2.0 * np.pi * f_base * t) * 0.82
            + np.sin(2.0 * np.pi * (f_base * 2.003) * t) * 0.14 * np.exp(-t * 5.0)
        ) * attack * decay
        if rev_amt < 0.25:
            rev_amt = 0.32
    elif sfx_kind == "bubble_fizz":
        wave = np.zeros(n, dtype="float64")
        n_bubbles = max(8, int(round(dur * 28)))
        for _ in range(n_bubbles):
            pos = int(rng.integers(0, max(1, n - int(sr * 0.06))))
            b_dur = float(rng.uniform(0.018, 0.055))
            bn = min(n - pos, max(32, int(sr * b_dur)))
            tb = np.linspace(0.0, b_dur, bn, endpoint=False)
            f0 = float(rng.uniform(280.0, 1150.0)) * p_scale
            f1 = f0 * float(rng.uniform(1.6, 2.5))
            bf = f0 + (f1 - f0) * (tb / b_dur)
            b_env = np.sin(np.pi * tb / b_dur) * np.exp(-tb * 35.0)
            amp = float(rng.uniform(0.22, 0.55))
            wave[pos : pos + bn] += np.sin(2.0 * np.pi * np.cumsum(bf) / sr) * b_env * amp
        fizz = sosfilt(_safe_sos([1400.0, 4800.0 + 1800.0 * bright], "bandpass"), rng.normal(0.0, 0.12, n))
        wave += fizz * np.sin(np.pi * t / dur)
    elif sfx_kind == "paper_flick":
        noise = rng.normal(0.0, 1.0, n)
        filt = sosfilt(_safe_sos([1200.0 * p_scale, (4800.0 + 2200.0 * bright) * p_scale], "bandpass"), noise)
        e1 = np.exp(-((t - dur * 0.22) / max(0.012, dur * 0.11)) ** 2)
        e2 = 0.72 * np.exp(-((t - dur * 0.58) / max(0.014, dur * 0.14)) ** 2)
        wave = filt * (e1 + e2)
    elif sfx_kind == "shimmer_reveal":
        ratios = (1.0, 1.498, 2.0, 2.996)
        root_f = 523.25 * p_scale * (0.85 + 0.3 * bright)
        env = np.minimum(1.0, t / min(0.18, dur * 0.28)) * np.exp(-t * (2.5 / max(0.3, dur)))
        wave = np.zeros(n, dtype="float64")
        for r_i, rat in enumerate(ratios):
            det = 1.0 + (r_i - 1.5) * 0.0025
            wave += np.sin(2.0 * np.pi * root_f * rat * det * t) * (0.45 / (r_i + 1.0))
        wave *= env
    elif sfx_kind == "pop":
        freq = np.linspace(480.0 * p_scale, 120.0 * p_scale, n)
        wave = np.sin(2.0 * np.pi * np.cumsum(freq) / sr) * np.exp(-t * 28.0)
    elif sfx_kind == "room_tone":
        raw_rt = rng.normal(0.0, 0.004, n)
        wave = sosfilt(_safe_sos([65.0, 420.0], "bandpass"), raw_rt)
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_wav), np.clip(wave, -0.05, 0.05).astype("float32"), sr)
        return out_wav
    else:
        # Gentle low-passed air breath (120-750 Hz, never harsh 300-4000 Hz vocal-band static noise).
        noise = rng.normal(0.0, 1.0, n)
        env = np.sin(np.pi * (t / dur)) ** 1.6
        wave = sosfilt(_safe_sos([120.0, 750.0], "bandpass"), noise) * env * 0.45

    if rev_amt > 0.01 and dur >= 0.06:
        ir_dur = min(0.4, 0.12 + 0.28 * rev_amt)
        ir_n = max(64, int(sr * ir_dur))
        ir_t = np.linspace(0.0, ir_dur, ir_n, endpoint=False)
        ir = rng.normal(0.0, 1.0, ir_n) * np.exp(-ir_t * (6.5 / ir_dur))
        ir = sosfilt(_safe_sos(2800.0 + 2500.0 * bright, "low"), ir)
        ir_peak = float(np.max(np.abs(ir))) + 1e-8
        ir /= ir_peak
        wet = fftconvolve(wave, ir, mode="full")[:n]
        wet_peak = float(np.max(np.abs(wet))) + 1e-8
        wet = wet / wet_peak * (float(np.max(np.abs(wave))) + 1e-8)
        wave = (1.0 - rev_amt * 0.45) * wave + (rev_amt * 0.45) * wet

    peak = float(np.max(np.abs(wave)))
    if peak > 1e-6:
        wave = wave / peak * 0.707  # -3 dBFS clean mastering headroom
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), wave.astype("float32"), sr)
    return out_wav


def _parse_ln_float(val: Any, fallback: float = -99.0) -> float:
    try:
        s = str(val).strip().lower()
        if s in ("-inf", "inf", "nan", ""):
            return fallback
        return float(s)
    except Exception:
        return fallback


def two_pass_loudnorm(
    in_wav: Path, out_wav: Path, target_lufs: float = -14.0, tp: float = -1.0
) -> dict[str, Any]:
    """Run FFmpeg Two-Pass Linear loudnorm with pre-AAC headroom and short-clip safe fallback."""
    dur_s = _probe_video_duration(in_wav)
    safe_tp = min(float(tp), -1.5)
    pass1 = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(in_wav),
            "-af",
            f"loudnorm=I={target_lufs}:LRA=11:TP={safe_tp}:print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", pass1.stderr, re.DOTALL)
    if not match:
        raise RuntimeError(f"Failed to parse loudnorm Pass 1 JSON: {pass1.stderr[-400:]}")
    stats = json.loads(match.group(0))
    input_i = _parse_ln_float(stats.get("input_i"), fallback=-99.0)
    input_lra = _parse_ln_float(stats.get("input_lra"), fallback=0.0)
    output_i = _parse_ln_float(stats.get("output_i"), fallback=-99.0)
    target_offset = _parse_ln_float(stats.get("target_offset"), fallback=0.0)

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    if input_i <= -60.0:
        # Pure silence: resample cleanly without boosting noise floor.
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(in_wav), "-ar", "48000", "-c:a", "pcm_s16le", str(out_wav)],
            capture_output=True,
            check=True,
        )
        return stats

    if dur_s < 4.0 or input_lra <= 0.01 or abs(target_offset) > 6.0 or output_i < target_lufs - 4.0:
        gain_db = max(-24.0, min(24.0, target_lufs - input_i))
        af = f"volume={gain_db:.2f}dB,alimiter=limit=0.813:attack=5:release=50:level=false"
        stats["fallback_mode"] = "linear_gain_limiter"
        stats["applied_gain_db"] = round(gain_db, 2)
    else:
        af = (
            f"loudnorm=I={target_lufs}:LRA=11:TP={safe_tp}"
            f":measured_I={stats['input_i']}"
            f":measured_LRA={stats['input_lra']}"
            f":measured_TP={stats['input_tp']}"
            f":measured_thresh={stats['input_thresh']}"
            f":offset={stats['target_offset']}"
            f":linear=true"
        )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(in_wav),
            "-af",
            af,
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True,
        check=True,
    )
    return stats


DIALOGUE_MIX_ANCHOR_LUFS = -18.0
SIDECHAIN_DUCK_EST_DB = 5.5
MUSIC_BALANCE_GAP_DB: dict[str, float] = {
    "underscore": 20.0,
    "balanced": 16.0,
    "cinematic": 14.0,
    "music_lead": 0.0,
}


def build_silence_windows_filter(
    silence_windows: list[dict[str, Any]] | None,
    max_dur_s: float = 3600.0,
) -> str:
    """Build click-free FFmpeg volume expression dipping music/ambience to 0 during intentional Silence Drops."""
    if not silence_windows:
        return ""
    factors: list[str] = []
    for raw in silence_windows:
        if not isinstance(raw, dict):
            continue
        try:
            s0 = max(0.0, float(raw.get("start_s", 0.0)))
            e0 = min(float(max_dur_s), float(raw.get("end_s", 0.0)))
        except (TypeError, ValueError):
            continue
        if e0 - s0 < 0.08:
            continue
        fade_ms = float(raw.get("fade_ms", 90.0) or 90.0)
        f = min(max(0.02, fade_ms / 1000.0), (e0 - s0) * 0.45)
        s1 = s0 + f
        e1 = e0 - f
        factors.append(
            f"(if(between(t,{s0:.3f},{s1:.3f}),1-(t-{s0:.3f})/{f:.3f},"
            f"if(between(t,{s1:.3f},{e1:.3f}),0,"
            f"if(between(t,{e1:.3f},{e0:.3f}),(t-{e1:.3f})/{f:.3f},1))))"
        )
    if not factors:
        return ""
    expr = "*".join(factors)
    return f"volume='{expr}':eval=frame"


def measure_audio_lufs(
    audio_path: Path, start_s: float = 0.0, duration_s: float | None = 60.0
) -> float | None:
    """Measure integrated LUFS via FFmpeg ebur128 (fallback to volumedetect mean_volume)."""
    try:
        cmd: list[str] = ["ffmpeg", "-nostats"]
        if start_s and float(start_s) > 0.0:
            cmd += ["-ss", f"{float(start_s):.3f}"]
        cmd += ["-i", str(audio_path)]
        if duration_s and float(duration_s) > 0.0:
            cmd += ["-t", f"{min(60.0, float(duration_s)):.3f}"]
        cmd += ["-af", "ebur128=peak=none", "-f", "null", "-"]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        hits = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", proc.stderr or "")
        if hits:
            val = float(hits[-1])
            if val > -68.0:
                return round(val, 2)
        vd_cmd: list[str] = ["ffmpeg", "-nostats"]
        if start_s and float(start_s) > 0.0:
            vd_cmd += ["-ss", f"{float(start_s):.3f}"]
        vd_cmd += ["-i", str(audio_path)]
        if duration_s and float(duration_s) > 0.0:
            vd_cmd += ["-t", f"{min(60.0, float(duration_s)):.3f}"]
        vd_cmd += ["-af", "volumedetect", "-f", "null", "-"]
        vd = subprocess.run(vd_cmd, capture_output=True, text=True, timeout=30)
        m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", vd.stderr or "")
        if m:
            val = float(m.group(1))
            if val > -68.0:
                return round(val, 2)
    except Exception:
        return None
    return None


def compute_music_mix_gain_db(
    dialogue_anchor_lufs: float,
    music_measured_lufs: float,
    balance_mode: str = "underscore",
    target_gap_db: float | None = None,
    legacy_volume: float | None = None,
    extra_gain_db: float = 0.0,
) -> dict[str, float]:
    """Calculate loudness-calibrated music gain (dB) relative to the anchored dialogue bed."""
    mode = str(balance_mode or "underscore").lower()
    if mode == "music_lead":
        applied = max(-24.0, min(12.0, float(extra_gain_db or 0.0)))
        bed = float(music_measured_lufs) + applied
        return {
            "applied_gain_db": round(applied, 2),
            "bed_lufs": round(bed, 2),
            "under_speech_lufs": round(bed, 2),
            "dialogue_to_music_gap_db": 0.0,
        }
    raw_gap = float(target_gap_db) if target_gap_db is not None else MUSIC_BALANCE_GAP_DB.get(mode, 21.0)
    effective_gap = max(4.0, min(36.0, raw_gap))
    base_gap = max(2.0, effective_gap - SIDECHAIN_DUCK_EST_DB)
    legacy_offset_db = 0.0
    if legacy_volume is not None and float(legacy_volume) > 0.0:
        legacy_offset_db = max(-10.0, min(6.0, 20.0 * math.log10(float(legacy_volume) / 0.24)))
    target_bed = float(dialogue_anchor_lufs) - base_gap + legacy_offset_db + float(extra_gain_db or 0.0)
    applied = max(-40.0, min(12.0, target_bed - float(music_measured_lufs)))
    bed = round(float(music_measured_lufs) + applied, 2)
    under_speech = round(bed - SIDECHAIN_DUCK_EST_DB, 2)
    actual_gap = round(float(dialogue_anchor_lufs) - under_speech, 2)
    return {
        "applied_gain_db": round(applied, 2),
        "bed_lufs": bed,
        "under_speech_lufs": under_speech,
        "dialogue_to_music_gap_db": actual_gap,
    }


def mix_four_layers(
    dialogue_wav: Path | None,
    out_wav: Path,
    music_path: Path | None = None,
    sfx_events: list[dict[str, Any]] | None = None,
    room_tone_path: Path | None = None,
    target_duration_s: float | None = None,
    music_start_s: float = 0.0,
    music_fade_out_s: float = 1.5,
    seamless_loop: bool = False,
    clip_audio_tracks: list[dict[str, Any]] | None = None,
    music_segments: list[dict[str, Any]] | None = None,
    music_balance_mode: str = "underscore",
    music_target_gap_db: float | None = None,
    silence_windows: list[dict[str, Any]] | None = None,
    telemetry_out: dict[str, Any] | None = None,
) -> Path:
    """Broadcast Auto-Mix: anchored dialogue + loudness-matched music + vocal-pocket EQ + sidechain + SFX."""
    has_dialogue = dialogue_wav is not None and dialogue_wav.exists()
    valid_music_segs = [
        seg
        for seg in (music_segments or [])
        if isinstance(seg, dict)
        and seg.get("path")
        and Path(str(seg["path"])).exists()
        and float(seg.get("end_s", 0.0)) > float(seg.get("start_s", 0.0))
    ]
    has_music = bool(valid_music_segs) or (music_path is not None and music_path.exists())
    valid_sfx = [
        ev for ev in (sfx_events or []) if ev.get("path") and Path(str(ev["path"])).exists()
    ]
    valid_clips = [
        ev
        for ev in (clip_audio_tracks or [])
        if ev.get("path")
        and Path(str(ev["path"])).exists()
        and str(ev.get("mode", "mute")).lower() in ("ambient", "soundbite")
    ]
    has_room = room_tone_path is not None and room_tone_path.exists()
    balance_mode = str(music_balance_mode or "underscore").lower()
    if balance_mode not in MUSIC_BALANCE_GAP_DB:
        balance_mode = "underscore"

    dur_s = float(target_duration_s or 0.0)
    if dur_s <= 0.0 and has_dialogue and dialogue_wav is not None:
        dur_s = _probe_video_duration(dialogue_wav)
    if dur_s <= 0.0:
        dur_s = 3.0

    # Pure dialogue passthrough when no extra layers exist.
    if has_dialogue and dialogue_wav is not None and not has_music and not valid_sfx and not has_room and not valid_clips:
        if telemetry_out is not None:
            dlg_l = measure_audio_lufs(dialogue_wav)
            telemetry_out.update(
                {
                    "has_dialogue": True,
                    "has_music": False,
                    "music_balance_mode": balance_mode,
                    "dialogue_measured_lufs": dlg_l,
                    "dialogue_anchor_lufs": DIALOGUE_MIX_ANCHOR_LUFS,
                    "vocal_pocket_eq": False,
                    "sidechain_ducking": False,
                    "sfx_count": 0,
                    "clip_ambient_count": 0,
                    "clip_soundbite_count": 0,
                }
            )
        return dialogue_wav

    inputs: list[str] = []
    fc: list[str] = []
    mix_labels: list[str] = []
    sc_sources: list[str] = []
    next_idx = 0
    dlg_measured_lufs: float | None = None

    if has_dialogue and dialogue_wav is not None:
        dlg_measured_lufs = measure_audio_lufs(dialogue_wav)
        dlg_ref = dlg_measured_lufs if dlg_measured_lufs is not None else -20.0
        dlg_gain_db = max(-12.0, min(12.0, DIALOGUE_MIX_ANCHOR_LUFS - dlg_ref))
        inputs += ["-i", str(dialogue_wav)]
        fc.append(
            f"[{next_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume={dlg_gain_db:.2f}dB,alimiter=limit=0.95:attack=5:release=50:level=false,"
            f"apad=whole_dur={dur_s:.3f},atrim=0:{dur_s:.3f}[dlg_main]"
        )
        mix_labels.append("[dlg_main]")
        sc_sources.append("[dlg_main]")
        next_idx += 1

    # Add real clip audio tracks (ambient or full soundbite with J/L-cut timing).
    for cidx, tr in enumerate(valid_clips):
        mode = str(tr.get("mode", "ambient")).lower()
        start_s = max(0.0, float(tr.get("start_s", 0.0)) - float(tr.get("j_cut_s", 0.0) or 0.0))
        delay_ms = max(0, int(round(start_s * 1000)))
        vol = float(tr.get("volume", 1.0 if mode == "soundbite" else 0.2))
        vol = max(0.05, min(2.0, vol))
        inputs += ["-i", str(tr["path"])]
        lbl = f"[clip{cidx}]"
        fc.append(
            f"[{next_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={vol:.3f},adelay={delay_ms}|{delay_ms},apad=whole_dur={dur_s:.3f},atrim=0:{dur_s:.3f}{lbl}"
        )
        mix_labels.append(lbl)
        if mode == "soundbite":
            sc_sources.append(lbl)
        next_idx += 1

    use_ducking = bool(sc_sources) and balance_mode != "music_lead"
    music_telemetry_samples: list[dict[str, float]] = []

    if valid_music_segs:
        seg_labels: list[str] = []
        for midx, seg in enumerate(valid_music_segs):
            s0 = max(0.0, float(seg.get("start_s", 0.0)))
            s1 = min(dur_s, max(s0 + 0.1, float(seg.get("end_s", dur_s))))
            seg_dur = max(0.1, s1 - s0)
            m_off = max(0.0, float(seg.get("music_offset_s", 0.0) or 0.0))
            fade_s = max(0.0, min(seg_dur * 0.45, float(seg.get("fade_s", 1.0))))
            if use_ducking:
                seg_lufs = measure_audio_lufs(Path(str(seg["path"])), start_s=m_off, duration_s=min(seg_dur, 60.0))
                m_ref = seg_lufs if seg_lufs is not None else -15.0
                g_info = compute_music_mix_gain_db(
                    dialogue_anchor_lufs=DIALOGUE_MIX_ANCHOR_LUFS,
                    music_measured_lufs=m_ref,
                    balance_mode=balance_mode,
                    target_gap_db=(
                        float(seg["target_gap_db"])
                        if seg.get("target_gap_db") is not None
                        else (float(music_target_gap_db) if music_target_gap_db is not None else None)
                    ),
                    legacy_volume=float(seg["volume"]) if seg.get("volume") is not None else None,
                    extra_gain_db=float(seg.get("gain_db") or 0.0),
                )
                vol_filter = f"volume={g_info['applied_gain_db']:.2f}dB"
                music_telemetry_samples.append({"measured_lufs": m_ref, **g_info})
            else:
                default_vol = 1.0
                vol = max(0.02, min(1.5, float(seg.get("volume", default_vol))))
                vol_filter = f"volume={vol:.3f}"
            if m_off > 0.0:
                inputs += ["-ss", f"{m_off:.3f}"]
            inputs += ["-stream_loop", "-1", "-i", str(seg["path"])]
            delay_ms = int(round(s0 * 1000))
            fade_chain = ""
            if fade_s > 0.05:
                fade_chain = f",afade=t=in:st=0:d={fade_s:.3f},afade=t=out:st={max(0.0, seg_dur - fade_s):.3f}:d={fade_s:.3f}"
            lbl = f"[mseg{midx}]"
            fc.append(
                f"[{next_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{seg_dur:.3f},asetpts=PTS-STARTPTS,{vol_filter}{fade_chain},adelay={delay_ms}|{delay_ms},apad=whole_dur={dur_s:.3f},atrim=0:{dur_s:.3f}{lbl}"
            )
            seg_labels.append(lbl)
            next_idx += 1
        mus_bus = "[mus_in]" if use_ducking else "[mus_main]"
        if len(seg_labels) == 1:
            fc.append(f"{seg_labels[0]}anull{mus_bus}")
        else:
            fc.append(f"{''.join(seg_labels)}amix=inputs={len(seg_labels)}:duration=longest:normalize=0,atrim=0:{dur_s:.3f}{mus_bus}")
        if use_ducking:
            if len(sc_sources) == 1:
                fc.append(f"{sc_sources[0]}asplit=2[sc_keep][sc_key]")
                old_lbl = sc_sources[0]
                mix_labels = ["[sc_keep]" if x == old_lbl else x for x in mix_labels]
            else:
                key_inputs = []
                for sidx, old_lbl in enumerate(sc_sources):
                    keep_lbl = f"[sck{sidx}]"
                    dup_lbl = f"[scd{sidx}]"
                    fc.append(f"{old_lbl}asplit=2{keep_lbl}{dup_lbl}")
                    mix_labels = [keep_lbl if x == old_lbl else x for x in mix_labels]
                    key_inputs.append(dup_lbl)
                fc.append(f"{''.join(key_inputs)}amix=inputs={len(key_inputs)}:duration=longest:normalize=0[sc_key]")
            fc.append("[mus_in]highpass=f=75,equalizer=f=2200:t=q:w=1.0:g=-4.5,treble=g=-3.5:f=4500[mus_eq]")
            fc.append(
                "[mus_eq][sc_key]sidechaincompress=threshold=0.04:ratio=2.4:knee=5:attack=55:release=320:makeup=1[mus_duck]"
            )
            sw_flt = build_silence_windows_filter(silence_windows, dur_s)
            if sw_flt:
                fc.append(f"[mus_duck]{sw_flt}[mus_drop]")
                mix_labels.append("[mus_drop]")
            else:
                mix_labels.append("[mus_duck]")
        else:
            sw_flt = build_silence_windows_filter(silence_windows, dur_s)
            if sw_flt:
                fc.append(f"[mus_main]{sw_flt}[mus_drop]")
                mix_labels.append("[mus_drop]")
            else:
                mix_labels.append("[mus_main]")
    elif has_music and music_path is not None:
        m_start = max(0.0, float(music_start_s or 0.0))
        if use_ducking:
            m_lufs = measure_audio_lufs(music_path, start_s=m_start, duration_s=min(dur_s, 60.0))
            m_ref = m_lufs if m_lufs is not None else -15.0
            g_info = compute_music_mix_gain_db(
                dialogue_anchor_lufs=DIALOGUE_MIX_ANCHOR_LUFS,
                music_measured_lufs=m_ref,
                balance_mode=balance_mode,
                target_gap_db=float(music_target_gap_db) if music_target_gap_db is not None else None,
            )
            vol_filter = f"volume={g_info['applied_gain_db']:.2f}dB"
            music_telemetry_samples.append({"measured_lufs": m_ref, **g_info})
        else:
            vol_filter = "volume=1.000"
        if m_start > 0.0:
            inputs += ["-ss", f"{m_start:.3f}"]
        inputs += ["-stream_loop", "-1", "-i", str(music_path)]
        mus_chain = f"[{next_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{dur_s:.3f},asetpts=PTS-STARTPTS,{vol_filter}"
        if seamless_loop and dur_s > 2.0:
            fade_s = min(0.8, dur_s * 0.15)
            mus_chain += f",afade=t=in:st=0:d={fade_s:.3f},afade=t=out:st={max(0.0, dur_s - fade_s):.3f}:d={fade_s:.3f}"
        elif music_fade_out_s and float(music_fade_out_s) > 0.05 and dur_s > 0.5:
            fd = min(float(music_fade_out_s), dur_s * 0.4)
            mus_chain += f",afade=t=out:st={max(0.0, dur_s - fd):.3f}:d={fd:.3f}"
        if use_ducking:
            fc.append(f"{mus_chain}[mus_in]")
            if len(sc_sources) == 1:
                fc.append(f"{sc_sources[0]}asplit=2[sc_keep][sc_key]")
                old_lbl = sc_sources[0]
                mix_labels = ["[sc_keep]" if x == old_lbl else x for x in mix_labels]
            else:
                key_inputs = []
                for sidx, old_lbl in enumerate(sc_sources):
                    keep_lbl = f"[sck{sidx}]"
                    dup_lbl = f"[scd{sidx}]"
                    fc.append(f"{old_lbl}asplit=2{keep_lbl}{dup_lbl}")
                    mix_labels = [keep_lbl if x == old_lbl else x for x in mix_labels]
                    key_inputs.append(dup_lbl)
                fc.append(f"{''.join(key_inputs)}amix=inputs={len(key_inputs)}:duration=longest:normalize=0[sc_key]")
            fc.append("[mus_in]highpass=f=75,equalizer=f=2200:t=q:w=1.0:g=-4.5,treble=g=-3.5:f=4500[mus_eq]")
            fc.append(
                "[mus_eq][sc_key]sidechaincompress=threshold=0.04:ratio=2.4:knee=5:attack=55:release=320:makeup=1[mus_duck]"
            )
            sw_flt = build_silence_windows_filter(silence_windows, dur_s)
            if sw_flt:
                fc.append(f"[mus_duck]{sw_flt}[mus_drop]")
                mix_labels.append("[mus_drop]")
            else:
                mix_labels.append("[mus_duck]")
        else:
            sw_flt = build_silence_windows_filter(silence_windows, dur_s)
            if sw_flt:
                fc.append(f"{mus_chain},{sw_flt}[mus_main]")
            else:
                fc.append(f"{mus_chain}[mus_main]")
            mix_labels.append("[mus_main]")
        next_idx += 1

    if telemetry_out is not None:
        base_tel: dict[str, Any] = {
            "has_dialogue": has_dialogue,
            "has_music": has_music,
            "music_balance_mode": balance_mode,
            "dialogue_measured_lufs": dlg_measured_lufs,
            "dialogue_anchor_lufs": DIALOGUE_MIX_ANCHOR_LUFS if has_dialogue else None,
            "vocal_pocket_eq": bool(has_music and use_ducking),
            "sidechain_ducking": bool(has_music and use_ducking),
            "sidechain_threshold": 0.04 if (has_music and use_ducking) else None,
            "sfx_count": len(valid_sfx),
            "silence_windows_count": len(silence_windows or []),
            "clip_ambient_count": sum(
                1 for c in valid_clips if str(c.get("mode", "")).lower() == "ambient"
            ),
            "clip_soundbite_count": sum(
                1 for c in valid_clips if str(c.get("mode", "")).lower() == "soundbite"
            ),
        }
        if music_telemetry_samples:
            primary_m = min(music_telemetry_samples, key=lambda x: x["dialogue_to_music_gap_db"])
            base_tel.update(
                {
                    "music_measured_lufs": primary_m["measured_lufs"],
                    "music_applied_gain_db": primary_m["applied_gain_db"],
                    "music_bed_lufs": primary_m["bed_lufs"],
                    "estimated_under_speech_lufs": primary_m["under_speech_lufs"],
                    "dialogue_to_music_gap_db": primary_m["dialogue_to_music_gap_db"],
                }
            )
        telemetry_out.update(base_tel)

    if has_room and room_tone_path is not None:
        inputs += ["-stream_loop", "-1", "-i", str(room_tone_path)]
        room_vol = 0.06 if (has_dialogue or has_music or valid_clips) else 0.15
        room_sw = build_silence_windows_filter(silence_windows, dur_s)
        room_sw_part = f",{room_sw}" if room_sw else ""
        fc.append(
            f"[{next_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{dur_s:.3f},volume={room_vol:.3f}{room_sw_part}[room]"
        )
        mix_labels.append("[room]")
        next_idx += 1

    # Pure silent video (no dialogue, no music, no room tone): generate quiet floor matching exact dur_s.
    if not mix_labels:
        inputs += ["-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={dur_s:.3f}"]
        fc.append(f"[{next_idx}:a]atrim=0:{dur_s:.3f}[silence]")
        mix_labels.append("[silence]")

    sfx_labels: list[str] = []
    for idx, ev in enumerate(valid_sfx):
        inputs += ["-i", str(ev["path"])]
        delay_ms = max(0, int(round(float(ev.get("start_s", 0.0)) * 1000)))
        if ev.get("gain_db") is not None:
            gdb = max(-36.0, min(6.0, float(ev["gain_db"])))
            vol_expr = f"volume={gdb:.2f}dB"
        else:
            vol = max(0.05, min(1.5, float(ev.get("volume", 0.55))))
            vol_expr = f"volume={vol:.3f}"
        fc.append(
            f"[{next_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,{vol_expr},adelay={delay_ms}|{delay_ms},apad=whole_dur={dur_s:.3f},atrim=0:{dur_s:.3f}[sfx{idx}]"
        )
        sfx_labels.append(f"[sfx{idx}]")
        next_idx += 1

    if len(sfx_labels) >= 3:
        fc.append(
            f"{''.join(sfx_labels)}amix=inputs={len(sfx_labels)}:duration=longest:normalize=0,"
            f"alimiter=limit=0.89:attack=5:release=60:level=false,atrim=0:{dur_s:.3f}[sfx_bus]"
        )
        mix_labels.append("[sfx_bus]")
    else:
        mix_labels.extend(sfx_labels)

    if len(mix_labels) == 1:
        fc.append(f"{mix_labels[0]}atrim=0:{dur_s:.3f}[aout]")
    else:
        fc.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=longest:normalize=0,atrim=0:{dur_s:.3f}[aout]"
        )
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(fc),
            "-map",
            "[aout]",
            "-t",
            f"{dur_s:.3f}",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True,
        check=True,
    )
    return out_wav


def _escape_ffmpeg_filter_path(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _video_matches_target_spec(video_in: Path, width: int, height: int, fps: int) -> bool:
    """Return True when video_in is already H.264 yuv420p at exact target dimensions & fps (safe for -c:v copy)."""
    try:
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height,pix_fmt,avg_frame_rate",
                "-of",
                "json",
                str(video_in),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if probe.returncode != 0:
            return False
        streams = (json.loads(probe.stdout) or {}).get("streams") or []
        if not streams:
            return False
        st = streams[0]
        if str(st.get("codec_name") or "").lower() != "h264":
            return False
        if str(st.get("pix_fmt") or "").lower() != "yuv420p":
            return False
        if int(st.get("width") or 0) != int(width) or int(st.get("height") or 0) != int(height):
            return False
        rate_str = str(st.get("avg_frame_rate") or "0/1")
        if "/" in rate_str:
            num, den = rate_str.split("/", 1)
            eff_fps = float(num) / max(1.0, float(den))
        else:
            eff_fps = float(rate_str)
        return abs(eff_fps - float(fps)) <= 0.15
    except Exception:
        return False


def generate_preview_mp4(final_mp4: Path, preview_mp4: Path) -> Path:
    """Encode lightweight 540p faststart preview.mp4 from final.mp4."""
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(final_mp4),
            "-vf",
            "scale='min(540,iw)':-2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "28",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(preview_mp4),
        ],
        capture_output=True,
        check=True,
    )
    return preview_mp4


def master_video_with_profile(
    video_in: Path,
    audio_in: Path | None,
    final_mp4: Path,
    preview_mp4: Path,
    delivery_profile: str = "social_9x16",
    anti_banding_grain: bool = False,
    target_lufs: float | None = None,
    music_path: Path | None = None,
    sfx_events: list[dict[str, Any]] | None = None,
    room_tone_path: Path | None = None,
    lut_path: Path | None = None,
    lut_strength: float = 0.5,
    burn_captions: bool = False,
    words: list[dict[str, Any]] | None = None,
    safe_zone: str = "universal_9x16",
    fonts_dir: Path | None = None,
    caption_font: str | None = None,
    caption_style: str = "word_highlight",
    custom_captions: list[dict[str, Any]] | None = None,
    fps_override: int | None = None,
    music_start_s: float = 0.0,
    music_fade_out_s: float = 1.5,
    seamless_loop: bool = False,
    clip_audio_tracks: list[dict[str, Any]] | None = None,
    target_duration_s: float | None = None,
    music_segments: list[dict[str, Any]] | None = None,
    music_balance_mode: str = "underscore",
    music_target_gap_db: float | None = None,
    silence_windows: list[dict[str, Any]] | None = None,
    premixed_audio_wav: Path | None = None,
    skip_preview: bool = False,
) -> dict[str, Any]:
    """Master video + 4-layer audio (or pre-approved master_mix.wav) + LUT + centered ASS captions + Two-Pass loudnorm."""
    profile = DELIVERY_PROFILES.get(delivery_profile, DELIVERY_PROFILES["social_9x16"])
    lufs = target_lufs if target_lufs is not None else profile["target_lufs"]
    video_dur = float(target_duration_s or _probe_video_duration(video_in))

    mixed_wav = final_mp4.parent / "_master_mix.wav"
    norm_wav = final_mp4.parent / "_master_norm.wav"
    audio_for_norm: Path | None = None
    mix_telemetry: dict[str, Any] = {}
    if premixed_audio_wav is not None and premixed_audio_wav.exists():
        # Reuse already-audited pre-render master_mix.wav (pad/trim gently to video_dur if needed).
        shutil.copy2(premixed_audio_wav, norm_wav)
        pre_lufs = measure_audio_lufs(norm_wav)
        pre_tp = None
        try:
            _eb = subprocess.run(
                ["ffmpeg", "-nostats", "-i", str(norm_wav), "-af", "ebur128=peak=true", "-f", "null", "-"],
                capture_output=True,
                text=True,
                timeout=20,
            )
            _l_hits = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", _eb.stderr or "")
            _p_hits = re.findall(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", _eb.stderr or "")
            if _l_hits:
                pre_lufs = float(_l_hits[-1])
            if _p_hits:
                pre_tp = float(_p_hits[-1])
        except Exception:
            pass
        ln_stats = {
            "premixed_reused": True,
            "measured_lufs": pre_lufs,
            "measured_tp": pre_tp,
            "target_lufs": lufs,
        }
        mix_telemetry = {
            "premixed_reused": True,
            "source_path": str(premixed_audio_wav),
            "measured_lufs": pre_lufs,
            "measured_tp": pre_tp,
        }
        tel_file = final_mp4.parent / "qc_reports" / "mix_telemetry.json"
        if tel_file.exists():
            try:
                loaded_t = json.loads(tel_file.read_text(encoding="utf-8"))
                if isinstance(loaded_t, dict):
                    mix_telemetry = {**loaded_t, **mix_telemetry}
            except Exception:
                pass
    else:
        audio_for_norm = mix_four_layers(
            dialogue_wav=audio_in,
            out_wav=mixed_wav,
            music_path=music_path,
            sfx_events=sfx_events,
            room_tone_path=room_tone_path,
            target_duration_s=video_dur,
            music_start_s=music_start_s,
            music_fade_out_s=music_fade_out_s,
            seamless_loop=seamless_loop,
            clip_audio_tracks=clip_audio_tracks,
            music_segments=music_segments,
            music_balance_mode=music_balance_mode,
            music_target_gap_db=music_target_gap_db,
            silence_windows=silence_windows,
            telemetry_out=mix_telemetry,
        )
        ln_stats = two_pass_loudnorm(
            audio_for_norm, norm_wav, target_lufs=lufs, tp=profile["true_peak_max"]
        )

    fps = int(fps_override) if fps_override in ALLOWED_FPS else int(profile["fps"])
    gop = max(1, int(round(fps * profile["gop_factor"])))
    base_vf = [
        f"scale={profile['width']}:{profile['height']}:force_original_aspect_ratio=decrease",
        f"pad={profile['width']}:{profile['height']}:(ow-iw)/2:(oh-ih)/2",
        "format=yuv420p",
    ]
    if anti_banding_grain:
        base_vf.append("noise=alls=2:allf=t")

    has_fonts_dir = (
        fonts_dir is not None
        and fonts_dir.exists()
        and (any(fonts_dir.glob("*.ttf")) or any(fonts_dir.glob("*.otf")))
    )
    chosen_font = caption_font or (
        "Be Vietnam Pro"
        if has_fonts_dir
        and fonts_dir is not None
        and (fonts_dir / "BeVietnamPro-Bold.ttf").exists()
        else "DejaVu Sans"
    )
    ass_path: Path | None = None
    ass_filter: str | None = None
    if burn_captions and (words or custom_captions) and str(caption_style).lower() != "none":
        ass_path = generate_ass_subtitles(
            words or [],
            final_mp4.parent / "_captions.ass",
            safe_zone=safe_zone,
            width=int(profile["width"]),
            height=int(profile["height"]),
            font_name=chosen_font,
            caption_style=caption_style,
            custom_captions=custom_captions,
        )
        if ass_path is not None:
            esc_ass = _escape_ffmpeg_filter_path(ass_path)
            if has_fonts_dir and fonts_dir is not None:
                ass_filter = f"ass='{esc_ass}':fontsdir='{_escape_ffmpeg_filter_path(fonts_dir)}'"
            else:
                ass_filter = f"ass='{esc_ass}'"

    use_lut = lut_path is not None and lut_path.exists() and lut_strength > 0.0
    can_stream_copy = (
        (not use_lut)
        and (not ass_filter)
        and (not anti_banding_grain)
        and _video_matches_target_spec(video_in, int(profile["width"]), int(profile["height"]), fps)
    )
    final_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_in),
        "-i",
        str(norm_wav),
    ]
    if can_stream_copy:
        cmd += [
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
        ]
    else:
        if use_lut and lut_path is not None:
            s = max(0.0, min(1.0, float(lut_strength)))
            escaped_lut = _escape_ffmpeg_filter_path(lut_path)
            post_blend = f",{ass_filter}" if ass_filter else ""
            fc = (
                f"[0:v]{','.join(base_vf)},split=2[orig][tolut];"
                f"[tolut]lut3d='{escaped_lut}'[graded];"
                f"[orig][graded]blend=all_mode=normal:all_opacity={s:.2f}{post_blend}[vout]"
            )
            cmd += ["-filter_complex", fc, "-map", "[vout]", "-map", "1:a:0"]
        else:
            vf_final = [*base_vf, ass_filter] if ass_filter else base_vf
            cmd += ["-map", "0:v:0", "-map", "1:a:0", "-vf", ",".join(vf_final)]

        cmd += [
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-preset",
            "medium",
            "-crf",
            str(profile.get("crf", 19)),
            "-maxrate",
            profile["max_rate"],
            "-bufsize",
            profile["buf_size"],
            "-r",
            str(fps),
            "-g",
            str(gop),
            "-keyint_min",
            str(gop),
            "-sc_threshold",
            "0",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
        ]

    cmd += [
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-shortest",
        "-movflags",
        "+faststart",
        str(final_mp4),
    ]
    subprocess.run(cmd, capture_output=True, check=True)
    if not skip_preview:
        generate_preview_mp4(final_mp4, preview_mp4)
    norm_wav.unlink(missing_ok=True)
    if audio_for_norm == mixed_wav:
        mixed_wav.unlink(missing_ok=True)
    return {
        "final_mp4": str(final_mp4),
        "preview_mp4": str(preview_mp4),
        "delivery_profile": delivery_profile,
        "fps": fps,
        "video_duration_s": round(video_dur, 3),
        "music_only_mode": audio_in is None or not audio_in.exists(),
        "target_lufs": lufs,
        "four_layer_mixed": audio_for_norm == mixed_wav,
        "premixed_reused": bool(ln_stats.get("premixed_reused")),
        "video_stream_copied": can_stream_copy,
        "lut_applied": bool(use_lut),
        "captions_burned": ass_path is not None,
        "caption_style": caption_style if ass_path is not None else "none",
        "caption_font": chosen_font if ass_path is not None else None,
        "audio_mix": mix_telemetry,
        "pass1_stats": ln_stats,
    }


def _fold_cue_text(s: str) -> str:
    """Fold Vietnamese diacritics & strip punctuation for word/phrase cue lookup."""
    return _norm_match_token(s)


def compile_audio_cues_ts(
    pdir: Path,
    fps: int = 30,
    segments_meta: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compile word_timestamps.json, beats.json & segments_meta into strictly typed scenes_src/_cues.ts."""
    sb_file = pdir / "storyboard.json"
    resolved_fps = int(fps or 30)
    if sb_file.exists():
        try:
            sb_data = json.loads(sb_file.read_text(encoding="utf-8"))
            sb_fps = int(sb_data.get("fps") or 0)
            if sb_fps in (24, 25, 30, 60):
                resolved_fps = sb_fps
        except Exception:
            pass

    audio_dir = pdir / "audio"
    ts_file = audio_dir / "word_timestamps.json"
    beats_file = audio_dir / "beats.json"
    seg_file = audio_dir / "segments_meta.json"

    raw_words: list[dict[str, Any]] = []
    if ts_file.exists():
        try:
            raw_words = list(json.loads(ts_file.read_text(encoding="utf-8")).get("words") or [])
        except Exception:
            raw_words = []

    raw_beats: dict[str, Any] = {}
    if beats_file.exists():
        try:
            raw_beats = json.loads(beats_file.read_text(encoding="utf-8")) or {}
        except Exception:
            raw_beats = {}

    segs: list[dict[str, Any]] = []
    if segments_meta:
        segs = [s for s in segments_meta if isinstance(s, dict)]
    elif seg_file.exists():
        try:
            loaded_segs = json.loads(seg_file.read_text(encoding="utf-8"))
            if isinstance(loaded_segs, list):
                segs = [s for s in loaded_segs if isinstance(s, dict)]
        except Exception:
            segs = []

    cue_words: list[dict[str, Any]] = []
    overlap_fixes = 0
    prev_end_s = 0.0
    for w in raw_words:
        txt = str(w.get("word") or "").strip()
        if not txt:
            continue
        raw_st = max(0.0, float(w.get("start", 0.0) or 0.0))
        if cue_words and raw_st < prev_end_s:
            overlap_fixes += 1
            st = prev_end_s
        else:
            st = raw_st
        en = max(st + 0.02, float(w.get("end", st + 0.08) or (st + 0.08)))
        prev_end_s = en
        item: dict[str, Any] = {
            "word": txt,
            "norm": _fold_cue_text(txt),
            "start": round(st, 3),
            "end": round(en, 3),
            "frameStart": int(round(st * resolved_fps)),
            "frameEnd": int(round(en * resolved_fps)),
        }
        if w.get("speaker") is not None:
            item["speaker"] = str(w["speaker"])
        if w.get("segment_index") is not None:
            item["segmentIndex"] = int(w["segment_index"])
        cue_words.append(item)

    pauses: list[dict[str, Any]] = []
    for i in range(1, len(cue_words)):
        prev_e = float(cue_words[i - 1]["end"])
        cur_s = float(cue_words[i]["start"])
        if cur_s - prev_e >= 0.25:
            pauses.append(
                {
                    "start": round(prev_e, 3),
                    "end": round(cur_s, 3),
                    "duration": round(cur_s - prev_e, 3),
                    "frameStart": int(round(prev_e * resolved_fps)),
                    "frameEnd": int(round(cur_s * resolved_fps)),
                    "kind": "breath",
                }
            )

    cue_segments: list[dict[str, Any]] = []
    for idx_s, s in enumerate(segs):
        st = max(0.0, float(s.get("start_s", 0.0) or 0.0))
        en = max(st, float(s.get("end_s", st) or st))
        stype = str(s.get("type") or "speech")
        seg_entry: dict[str, Any] = {
            "index": int(s.get("index", idx_s)),
            "type": stype,
            "start": round(st, 3),
            "end": round(en, 3),
            "frameStart": int(round(st * resolved_fps)),
            "frameEnd": int(round(en * resolved_fps)),
        }
        if s.get("speaker"):
            seg_entry["speaker"] = str(s["speaker"])
        cue_segments.append(seg_entry)
        if stype == "clip_pause" and (en - st) >= 0.2:
            pauses.append(
                {
                    "start": round(st, 3),
                    "end": round(en, 3),
                    "duration": round(en - st, 3),
                    "frameStart": int(round(st * resolved_fps)),
                    "frameEnd": int(round(en * resolved_fps)),
                    "kind": "clip_pause",
                }
            )
    pauses.sort(key=lambda x: x["start"])

    beats_s: list[float] = []
    for b in raw_beats.get("beats") or []:
        if isinstance(b, (int, float)):
            beats_s.append(round(float(b), 3))
        elif isinstance(b, dict) and isinstance(b.get("time_s"), (int, float)):
            beats_s.append(round(float(b["time_s"]), 3))

    drops_s: list[float] = []
    for d in raw_beats.get("drops") or []:
        if isinstance(d, (int, float)):
            drops_s.append(round(float(d), 3))
        elif isinstance(d, dict) and isinstance(d.get("time_s"), (int, float)):
            drops_s.append(round(float(d["time_s"]), 3))

    bpm = round(float(raw_beats.get("bpm") or 0.0), 2)
    best_start_s = round(float(raw_beats.get("best_start_s") or 0.0), 3)
    # When voice cues exist, keep CUE_DURATION_S anchored to speech/segments rather than a 3-minute music file!
    voice_end_s = max(
        [0.0]
        + [float(w["end"]) for w in cue_words]
        + [float(s["end"]) for s in cue_segments]
    )
    music_end_s = max([0.0, float(raw_beats.get("duration_s") or 0.0)] + beats_s[-1:])
    duration_s = round(voice_end_s if voice_end_s > 0.0 else music_end_s, 3)

    ts_src = f"""// Auto-generated by OneAll Studio v10.0 Audio-Locked Cue Compiler. Do not edit manually.
export interface CueWord {{
  word: string;
  norm: string;
  start: number;
  end: number;
  frameStart: number;
  frameEnd: number;
  speaker?: string;
  segmentIndex?: number;
}}

export interface CueSegment {{
  index: number;
  type: string;
  start: number;
  end: number;
  frameStart: number;
  frameEnd: number;
  speaker?: string;
}}

export interface CuePause {{
  start: number;
  end: number;
  duration: number;
  frameStart: number;
  frameEnd: number;
  kind: string;
}}

export const CUE_FPS: number = {resolved_fps};
export const CUE_DURATION_S: number = {duration_s};
export const CUE_BPM: number = {bpm};
export const CUE_BEST_START_S: number = {best_start_s};
export const CUE_WORDS: readonly CueWord[] = {json.dumps(cue_words, ensure_ascii=False)};
export const CUE_SEGMENTS: readonly CueSegment[] = {json.dumps(cue_segments, ensure_ascii=False)};
export const CUE_PAUSES: readonly CuePause[] = {json.dumps(pauses, ensure_ascii=False)};
export const CUE_BEATS_S: readonly number[] = {json.dumps(beats_s)};
export const CUE_DROPS_S: readonly number[] = {json.dumps(drops_s)};

function _foldCueToken(input: string): string {{
  return input
    .normalize("NFD")
    .replace(/[\\u0300-\\u036f]/g, "")
    .replace(/đ/g, "d")
    .replace(/Đ/g, "D")
    .toLowerCase()
    .replace(/[^a-z0-9]/g, "");
}}

export function secToFrame(sec: number, fps: number = CUE_FPS): number {{
  return Math.max(0, Math.round(sec * fps));
}}

export function atWord(
  needle: string,
  occurrence = 0,
  fallbackSec = 0,
): {{ start: number; end: number; frameStart: number; frameEnd: number }} {{
  const parts = needle.trim().split(/\\s+/).map(_foldCueToken).filter(Boolean);
  if (parts.length > 0 && CUE_WORDS.length > 0) {{
    let hits = 0;
    for (let i = 0; i <= CUE_WORDS.length - parts.length; i++) {{
      let match = true;
      for (let j = 0; j < parts.length; j++) {{
        if (CUE_WORDS[i + j].norm !== parts[j]) {{
          match = false;
          break;
        }}
      }}
      if (match) {{
        if (hits === occurrence) {{
          const first = CUE_WORDS[i];
          const last = CUE_WORDS[i + parts.length - 1];
          return {{
            start: first.start,
            end: last.end,
            frameStart: first.frameStart,
            frameEnd: last.frameEnd,
          }};
        }}
        hits++;
      }}
    }}
  }}
  const fs = secToFrame(fallbackSec);
  return {{ start: fallbackSec, end: fallbackSec + 0.3, frameStart: fs, frameEnd: fs + secToFrame(0.3) }};
}}

/**
 * Find a spoken phrase strictly within [minSec, maxSec] — eliminates cross-segment word collisions
 * when a word appears in multiple acts/chapters.
 */
export function atWordInRange(
  needle: string,
  minSec: number,
  maxSec: number,
  fallbackSec?: number,
): {{ start: number; end: number; frameStart: number; frameEnd: number }} {{
  const parts = needle.trim().split(/\\s+/).map(_foldCueToken).filter(Boolean);
  if (parts.length > 0 && CUE_WORDS.length > 0) {{
    for (let i = 0; i <= CUE_WORDS.length - parts.length; i++) {{
      const first = CUE_WORDS[i];
      if (first.start < minSec - 0.15 || first.start > maxSec + 0.15) continue;
      let match = true;
      for (let j = 0; j < parts.length; j++) {{
        if (CUE_WORDS[i + j].norm !== parts[j]) {{
          match = false;
          break;
        }}
      }}
      if (match) {{
        const last = CUE_WORDS[i + parts.length - 1];
        return {{
          start: first.start,
          end: last.end,
          frameStart: first.frameStart,
          frameEnd: last.frameEnd,
        }};
      }}
    }}
  }}
  const fb = fallbackSec ?? minSec;
  const fs = secToFrame(fb);
  return {{ start: fb, end: fb + 0.3, frameStart: fs, frameEnd: fs + secToFrame(0.3) }};
}}

/**
 * Find a spoken phrase strictly inside a specific segment index from CUE_SEGMENTS.
 * Preferred over global atWord() so repeated words never jump to an earlier segment.
 */
export function atWordInSeg(
  segIndex: number,
  needle: string,
  fallbackSec?: number,
): {{ start: number; end: number; frameStart: number; frameEnd: number }} {{
  const seg = CUE_SEGMENTS.find((s) => s.index === segIndex);
  if (!seg) {{
    return atWord(needle, 0, fallbackSec ?? 0);
  }}
  return atWordInRange(needle, seg.start, seg.end, fallbackSec ?? seg.start);
}}

export function segmentRange(index: number): {{
  start: number;
  end: number;
  frameStart: number;
  frameEnd: number;
  durationFrames: number;
}} {{
  const seg = CUE_SEGMENTS.find((s) => s.index === index);
  if (!seg) {{
    return {{ start: 0, end: 0, frameStart: 0, frameEnd: 0, durationFrames: 0 }};
  }}
  return {{
    start: seg.start,
    end: seg.end,
    frameStart: seg.frameStart,
    frameEnd: seg.frameEnd,
    durationFrames: Math.max(0, seg.frameEnd - seg.frameStart),
  }};
}}

export function nearestBeat(sec: number): number {{
  if (CUE_BEATS_S.length === 0) return sec;
  let best = CUE_BEATS_S[0];
  let bestDist = Math.abs(best - sec);
  for (let i = 1; i < CUE_BEATS_S.length; i++) {{
    const d = Math.abs(CUE_BEATS_S[i] - sec);
    if (d < bestDist) {{
      best = CUE_BEATS_S[i];
      bestDist = d;
    }}
  }}
  return best;
}}

export function nearestBeatFrame(sec: number, fps: number = CUE_FPS): number {{
  return secToFrame(nearestBeat(sec), fps);
}}

export function cueSpanProgress(
  frame: number,
  startSec: number,
  endSec: number,
  fps: number = CUE_FPS,
): number {{
  const s = startSec * fps;
  const e = Math.max(s + 1, endSec * fps);
  return Math.max(0, Math.min(1, (frame - s) / (e - s)));
}}
"""
    scenes_dir = pdir / "scenes_src"
    scenes_dir.mkdir(parents=True, exist_ok=True)
    out_file = scenes_dir / "_cues.ts"
    out_file.write_text(ts_src, encoding="utf-8")

    # Inspect final monotonic word timestamps for any residual opening lag or burst cramming.
    timing_warnings: list[str] = []
    if cue_segments:
        for seg in cue_segments:
            if seg.get("type") != "speech":
                continue
            s0 = float(seg["start"])
            s1 = float(seg["end"])
            if (s1 - s0) < 1.5:
                continue
            sw = [
                w for w in cue_words
                if (w.get("segmentIndex") == seg["index"])
                or (w.get("segmentIndex") is None and float(w["start"]) >= s0 - 0.05 and float(w["end"]) <= s1 + 0.15)
            ]
            if not sw:
                timing_warnings.append(f"Seg {seg['index']} ({s0:.2f}-{s1:.2f}s) has 0 aligned words.")
                continue
            lag = float(sw[0]["start"]) - s0
            if lag > 0.90:
                timing_warnings.append(f"Seg {seg['index']} opening lag {lag:.2f}s (starts {sw[0]['start']:.2f}s vs {s0:.2f}s).")
    if len(cue_words) >= 6:
        for i in range(0, len(cue_words) - 5):
            ws = float(cue_words[i]["start"])
            we = float(cue_words[i + 5]["end"])
            wps = 6.0 / max(0.05, we - ws)
            if wps > 7.2:
                snippet = " ".join(w["word"] for w in cue_words[i : i + 6])
                timing_warnings.append(f"Fast caption burst {wps:.1f} words/s at {ws:.2f}s ('{snippet[:42]}').")
                if len(timing_warnings) >= 8:
                    break

    # Auto-generate single-track human/AI-readable timeline_master.md (00.00s -> end)
    total_frames = max(1, int(round(duration_s * resolved_fps)))
    timing_status_line = (
        "- **Timing Check:** OK (0 anomalies)"
        if not timing_warnings
        else f"- **Timing Warnings ({len(timing_warnings)}):** " + " ; ".join(timing_warnings[:4])
    )
    tl_lines: list[str] = [
        f"# TIMELINE MASTER — {duration_s:.2f}s ({total_frames} frames @ {resolved_fps}fps)",
        "",
        f"- **Words:** {len(cue_words)} | **Segments:** {len(cue_segments)} | **Pauses:** {len(pauses)} | **BPM:** {bpm} | **Beats:** {len(beats_s)} | **Drops:** {len(drops_s)}",
        timing_status_line,
        "- **Code sync:** import `{ atWord, segmentRange, CUE_WORDS, CUE_BEATS_S, CUE_DROPS_S }` from `./_cues`",
        "",
    ]
    if cue_words or cue_segments:
        if cue_segments:
            prev_seg_end = 0.0
            for seg in cue_segments:
                s0 = float(seg["start"])
                s1 = float(seg["end"])
                if s0 - prev_seg_end >= 0.25:
                    pf0 = int(round(prev_seg_end * resolved_fps))
                    pf1 = int(round(s0 * resolved_fps))
                    tl_lines.append(
                        f"[{prev_seg_end:05.2f}s - {s0:05.2f}s | f{pf0}-f{pf1}] PAUSE {s0 - prev_seg_end:.2f}s"
                    )
                    tl_lines.append("")
                seg_words = [
                    w for w in cue_words
                    if (w.get("segmentIndex") == seg["index"])
                    or (w.get("segmentIndex") is None and float(w["start"]) >= s0 - 0.05 and float(w["end"]) <= s1 + 0.15)
                ]
                spk = f" ({seg['speaker']})" if seg.get("speaker") else ""
                tl_lines.append(
                    f"[{s0:05.2f}s - {s1:05.2f}s | f{seg['frameStart']}-f{seg['frameEnd']}] Seg {seg['index']}{spk} [{seg['type']}]"
                )
                if seg_words:
                    spoken_line = " ".join(w["word"] for w in seg_words)
                    tl_lines.append(f'  "{spoken_line}"')
                    word_ticks = " | ".join(
                        f'{w["word"]}@{w["start"]:.2f}s(f{w["frameStart"]})' for w in seg_words
                    )
                    tl_lines.append(f"  words: {word_ticks}")
                tl_lines.append("")
                prev_seg_end = max(prev_seg_end, s1)
        else:
            chunks_w: list[list[dict[str, Any]]] = []
            cur_chunk: list[dict[str, Any]] = []
            for w in cue_words:
                if cur_chunk and (float(w["start"]) - float(cur_chunk[-1]["end"])) >= 0.35:
                    chunks_w.append(cur_chunk)
                    cur_chunk = []
                cur_chunk.append(w)
            if cur_chunk:
                chunks_w.append(cur_chunk)
            prev_c_end = 0.0
            for ci, ch in enumerate(chunks_w):
                c0 = float(ch[0]["start"])
                c1 = float(ch[-1]["end"])
                if c0 - prev_c_end >= 0.35:
                    tl_lines.append(
                        f"[{prev_c_end:05.2f}s - {c0:05.2f}s | f{int(round(prev_c_end * resolved_fps))}-f{int(round(c0 * resolved_fps))}] PAUSE {c0 - prev_c_end:.2f}s"
                    )
                    tl_lines.append("")
                tl_lines.append(
                    f"[{c0:05.2f}s - {c1:05.2f}s | f{ch[0]['frameStart']}-f{ch[-1]['frameEnd']}] Beat {ci}"
                )
                tl_lines.append('  "' + " ".join(w["word"] for w in ch) + '"')
                tl_lines.append(
                    "  words: " + " | ".join(f'{w["word"]}@{w["start"]:.2f}s(f{w["frameStart"]})' for w in ch)
                )
                tl_lines.append("")
                prev_c_end = c1
    if beats_s or drops_s:
        tl_lines.append("## Music Beats & Drops")
        if drops_s:
            tl_lines.append(
                "- **Drops:** " + ", ".join(f"{d:.2f}s(f{int(round(d * resolved_fps))})" for d in drops_s[:24])
            )
        if beats_s:
            tl_lines.append(
                "- **Beats (first 60):** " + ", ".join(f"{b:.2f}s(f{int(round(b * resolved_fps))})" for b in beats_s[:60])
            )
        tl_lines.append("")

    timeline_md_path = pdir / "timeline_master.md"
    timeline_md_path.write_text("\n".join(tl_lines).strip() + "\n", encoding="utf-8")

    return {
        "cues_file": "scenes_src/_cues.ts",
        "timeline_master_file": "timeline_master.md",
        "fps": resolved_fps,
        "duration_s": duration_s,
        "bpm": bpm,
        "word_count": len(cue_words),
        "segment_count": len(cue_segments),
        "pause_count": len(pauses),
        "beat_count": len(beats_s),
        "drop_count": len(drops_s),
        "overlap_fixes": overlap_fixes,
        "timing_warnings": timing_warnings,
    }
