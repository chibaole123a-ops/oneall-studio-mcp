"""Unified Cue-Graph Compiler (v12.0): single choreography.json -> scenes_src/_score.ts (w/ WORLD_CAMERA_STOPS & overlaps) + audio/compiled_mix_cues.json."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any


def _fold_cue_token(input_text: str) -> str:
    """Vietnamese diacritic-folding token normalizer matching mastering.py _cues.ts."""
    decomposed = unicodedata.normalize("NFD", str(input_text or ""))
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    stripped = stripped.replace("đ", "d").replace("Đ", "D").lower()
    return re.sub(r"[^a-z0-9]", "", stripped)


def _safe_ts_key(raw_id: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", str(raw_id or "").strip())
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"b_{cleaned}"
    return cleaned


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _build_pauses(
    words: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    min_gap_s: float = 0.25,
) -> list[dict[str, float]]:
    pauses: list[dict[str, float]] = []
    for i in range(len(words) - 1):
        try:
            end_a = float(words[i].get("end", 0.0) or 0.0)
            start_b = float(words[i + 1].get("start", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if (start_b - end_a) >= min_gap_s:
            pauses.append({"start": round(end_a, 3), "end": round(start_b, 3), "duration": round(start_b - end_a, 3)})
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        if str(seg.get("type") or "") == "clip_pause":
            try:
                st = float(seg.get("start_s", seg.get("start", 0.0)) or 0.0)
                en = float(seg.get("end_s", seg.get("end", 0.0)) or 0.0)
            except (TypeError, ValueError):
                continue
            if (en - st) >= 0.2:
                pauses.append({"start": round(st, 3), "end": round(en, 3), "duration": round(en - st, 3)})
    pauses.sort(key=lambda x: x["start"])
    return pauses


def _match_word_phrase(
    words: list[dict[str, Any]],
    needle: str,
    occurrence: int = 0,
) -> tuple[float, float] | None:
    parts = [_fold_cue_token(tok) for tok in str(needle or "").strip().split()]
    parts = [p for p in parts if p]
    if not parts or not words:
        return None
    norms = [_fold_cue_token(str(w.get("word") or w.get("norm") or "")) for w in words]
    hits = 0
    for i in range(0, len(norms) - len(parts) + 1):
        if all(norms[i + j] == parts[j] for j in range(len(parts))):
            if hits == occurrence:
                try:
                    st = float(words[i].get("start", 0.0) or 0.0)
                    en = float(words[i + len(parts) - 1].get("end", st + 0.2) or (st + 0.2))
                    return st, en
                except (TypeError, ValueError):
                    return None
            hits += 1
    return None


def _nearest_beat(beats_s: list[float], sec: float) -> float:
    if not beats_s:
        return sec
    return min(beats_s, key=lambda b: abs(b - sec))


def _resolve_anchor(
    anchor: Any,
    words: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    pauses: list[dict[str, float]],
    beats_s: list[float],
    fallback_s: float,
    label: str,
    unresolved: list[str],
    drops_s: list[float] | None = None,
) -> float:
    if anchor is None:
        return max(0.0, fallback_s)
    if isinstance(anchor, (int, float)):
        return max(0.0, float(anchor))
    if not isinstance(anchor, dict):
        unresolved.append(f"{label}: invalid anchor {anchor!r}")
        return max(0.0, fallback_s)

    offset_s = float(anchor.get("offset_s", 0.0) or 0.0)
    beat_snap = bool(anchor.get("beat_snap", False))

    def _finalize(val: float) -> float:
        out = max(0.0, val)
        if beat_snap and beats_s:
            nb = _nearest_beat(beats_s, out)
            if abs(nb - out) <= 0.35:
                out = nb
        return round(out, 3)

    if "time_s" in anchor and anchor["time_s"] is not None:
        return _finalize(float(anchor["time_s"]) + offset_s)

    if "word" in anchor and anchor["word"] is not None:
        needle = str(anchor["word"])
        occ = int(anchor.get("occurrence", 0) or 0)
        matched = _match_word_phrase(words, needle, occ)
        if matched is not None:
            base = matched[1] if anchor.get("edge") == "end" else matched[0]
            return _finalize(base + offset_s)
        unresolved.append(f"{label}: word '{needle}' (occ={occ}) not found in word_timestamps")
        return _finalize(fallback_s + offset_s)

    if "segment" in anchor and anchor["segment"] is not None:
        seg_idx = int(anchor["segment"])
        found = next(
            (s for s in segments if int(s.get("index", -1)) == seg_idx),
            segments[seg_idx] if 0 <= seg_idx < len(segments) else None,
        )
        if found is not None:
            base = float(found.get("start_s", found.get("start", 0.0)) or 0.0)
            return _finalize(base + offset_s)
        unresolved.append(f"{label}: segment {seg_idx} not found")
        return _finalize(fallback_s + offset_s)

    if "segment_end" in anchor and anchor["segment_end"] is not None:
        seg_idx = int(anchor["segment_end"])
        found = next(
            (s for s in segments if int(s.get("index", -1)) == seg_idx),
            segments[seg_idx] if 0 <= seg_idx < len(segments) else None,
        )
        if found is not None:
            base = float(found.get("end_s", found.get("end", 0.0)) or 0.0)
            return _finalize(base + offset_s)
        unresolved.append(f"{label}: segment_end {seg_idx} not found")
        return _finalize(fallback_s + offset_s)

    if "pause" in anchor and anchor["pause"] is not None:
        p_idx = int(anchor["pause"])
        if 0 <= p_idx < len(pauses):
            base = pauses[p_idx]["end"] if anchor.get("edge") == "end" else pauses[p_idx]["start"]
            return _finalize(base + offset_s)
        unresolved.append(f"{label}: pause {p_idx} not found (available={len(pauses)})")
        return _finalize(fallback_s + offset_s)

    if "beat_index" in anchor and anchor["beat_index"] is not None:
        b_idx = int(anchor["beat_index"])
        if 0 <= b_idx < len(beats_s):
            return _finalize(beats_s[b_idx] + offset_s)
        unresolved.append(f"{label}: beat_index {b_idx} not found (available={len(beats_s)})")
        return _finalize(fallback_s + offset_s)

    if "drop_index" in anchor and anchor["drop_index"] is not None:
        d_list = drops_s or []
        d_idx = int(anchor["drop_index"])
        if 0 <= d_idx < len(d_list):
            return _finalize(d_list[d_idx] + offset_s)
        unresolved.append(f"{label}: drop_index {d_idx} not found (available={len(d_list)})")
        return _finalize(fallback_s + offset_s)

    if "beat_near_s" in anchor and anchor["beat_near_s"] is not None:
        target = float(anchor["beat_near_s"])
        return _finalize(_nearest_beat(beats_s, target) + offset_s)

    unresolved.append(f"{label}: unrecognized anchor keys {sorted(anchor.keys())}")
    return _finalize(fallback_s + offset_s)


def _extract_inline_anchor(obj: dict[str, Any]) -> Any:
    """Extract either explicit obj['anchor'] or shorthand inline anchor keys (word, beat_index, drop_index, etc.)."""
    if obj.get("anchor") is not None:
        return obj["anchor"]
    anchor_keys = ("word", "segment", "segment_end", "pause", "beat_index", "drop_index", "beat_near_s", "time_s")
    if any(obj.get(k) is not None for k in anchor_keys):
        extracted: dict[str, Any] = {}
        for k in (*anchor_keys, "occurrence", "edge", "offset_s", "beat_snap"):
            if obj.get(k) is not None:
                extracted[k] = obj[k]
        return extracted
    return None


def compile_choreography(
    pdir: Path,
    choreography_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile choreography.json against measured audio cues into _score.ts and compiled_mix_cues.json."""
    choreo_path = pdir / "choreography.json"
    if choreography_data is None:
        choreo = _load_json(choreo_path, {})
    else:
        choreo = choreography_data
        choreo_path.parent.mkdir(parents=True, exist_ok=True)
        choreo_path.write_text(json.dumps(choreo, ensure_ascii=False, indent=2), encoding="utf-8")

    if not isinstance(choreo, dict):
        raise ValueError("choreography.json must be a JSON object.")

    sb = _load_json(pdir / "storyboard.json", {})
    wt = _load_json(pdir / "audio" / "word_timestamps.json", {})
    seg_meta_raw = _load_json(pdir / "audio" / "segments_meta.json", [])
    beats_raw = _load_json(pdir / "audio" / "beats.json", {})

    words: list[dict[str, Any]] = [w for w in (wt.get("words") or []) if isinstance(w, dict)] if isinstance(wt, dict) else []
    segments: list[dict[str, Any]] = (
        [s for s in seg_meta_raw if isinstance(s, dict)]
        if isinstance(seg_meta_raw, list)
        else [s for s in ((seg_meta_raw or {}).get("segments") or []) if isinstance(s, dict)]
    )
    pauses = _build_pauses(words, segments)

    beats_s: list[float] = []
    drops_s: list[float] = []
    if isinstance(beats_raw, dict):
        for b in beats_raw.get("beats") or []:
            if isinstance(b, (int, float)):
                beats_s.append(round(float(b), 3))
            elif isinstance(b, dict) and isinstance(b.get("time_s"), (int, float)):
                beats_s.append(round(float(b["time_s"]), 3))
        for d in beats_raw.get("drops") or []:
            if isinstance(d, (int, float)):
                drops_s.append(round(float(d), 3))
            elif isinstance(d, dict) and isinstance(d.get("time_s"), (int, float)):
                drops_s.append(round(float(d["time_s"]), 3))

    fps = int(choreo.get("fps") or (sb.get("fps") if isinstance(sb, dict) else None) or 30)
    fps = max(1, min(120, fps))

    sb_total_s = sum(
        max(0.0, float(s.get("duration_s", 0.0) or 0.0))
        for s in ((sb.get("scenes") if isinstance(sb, dict) else None) or [])
        if isinstance(s, dict)
    )
    primary_duration_candidates = (
        [0.0, sb_total_s, float(choreo.get("duration_s", 0.0) or 0.0)]
        + [float(w.get("end", 0.0) or 0.0) for w in words]
        + [float(s.get("end_s", s.get("end", 0.0)) or 0.0) for s in segments]
    )
    total_duration_s = max(primary_duration_candidates)
    if total_duration_s <= 0.0 and beats_s:
        total_duration_s = float(beats_s[-1])

    raw_beats = [b for b in (choreo.get("beats") or []) if isinstance(b, dict)]
    unresolved: list[str] = []
    resolved_starts: list[float] = []
    cursor = 0.0

    for idx, beat in enumerate(raw_beats):
        bid = str(beat.get("id") or f"beat_{idx + 1:02d}")
        anchor = beat.get("anchor")
        explicit_start = beat.get("start_s")
        explicit_end = beat.get("end_s")
        if anchor is not None:
            start_s = _resolve_anchor(anchor, words, segments, pauses, beats_s, cursor, f"{bid}.anchor", unresolved, drops_s=drops_s)
        elif isinstance(explicit_start, (int, float)):
            start_s = round(max(0.0, float(explicit_start)), 3)
        else:
            start_s = round(max(0.0, cursor), 3)
        resolved_starts.append(start_s)
        if isinstance(explicit_end, (int, float)) and float(explicit_end) > start_s + 0.05:
            cursor = max(cursor, float(explicit_end))
        else:
            dur_hint = float(beat.get("duration_s", 3.0) or 3.0)
            cursor = max(cursor, start_s + max(0.2, dur_hint))

    compiled_beats: list[dict[str, Any]] = []
    compiled_cues: dict[str, dict[str, Any]] = {}
    world_camera_stops: list[dict[str, Any]] = []
    sfx_events: list[dict[str, Any]] = []
    clip_audio_events: list[dict[str, Any]] = []
    music_segments: list[dict[str, Any]] = []
    medium_mix: dict[str, int] = {}
    thumbnail_time_s: float | None = None
    max_beat_gap_s = 0.0
    total_micro_beats = 0
    overlap_transition_count = 0
    used_keys: set[str] = set()

    for idx, beat in enumerate(raw_beats):
        raw_id = str(beat.get("id") or f"beat_{idx + 1:02d}")
        ts_key = _safe_ts_key(raw_id, f"beat_{idx + 1:02d}")
        if ts_key in used_keys:
            ts_key = f"{ts_key}_{idx + 1}"
        used_keys.add(ts_key)

        start_s = round(resolved_starts[idx], 3)
        explicit_end = beat.get("end_s")
        if beat.get("end_anchor") is not None:
            end_s = _resolve_anchor(
                beat.get("end_anchor"),
                words,
                segments,
                pauses,
                beats_s,
                start_s + float(beat.get("duration_s", 3.0) or 3.0),
                f"{raw_id}.end_anchor",
                unresolved,
                drops_s=drops_s,
            )
        elif isinstance(explicit_end, (int, float)) and float(explicit_end) > start_s + 0.05:
            end_s = float(explicit_end)
        elif idx + 1 < len(resolved_starts) and resolved_starts[idx + 1] > start_s + 0.05:
            end_s = resolved_starts[idx + 1]
        elif beat.get("duration_s") is not None:
            end_s = start_s + max(0.2, float(beat["duration_s"]))
        elif total_duration_s > start_s + 0.05:
            end_s = total_duration_s
        else:
            end_s = start_s + 3.0

        end_s = round(max(start_s + 0.1, end_s), 3)
        dur_s = round(end_s - start_s, 3)
        if idx > 0:
            prev_end = compiled_beats[-1]["end"]
            max_beat_gap_s = max(max_beat_gap_s, round(max(0.0, start_s - prev_end), 3))

        medium = str(beat.get("visual_medium") or beat.get("medium") or "2d_mechanism")
        medium_mix[medium] = medium_mix.get(medium, 0) + 1

        frame_start = int(round(start_s * fps))
        frame_end = max(frame_start + 1, int(round(end_s * fps)))
        transition_in = str(beat.get("transition_in") or "")
        tr_low = transition_in.strip().lower()
        raw_overlap = beat.get("overlap_frames")
        if isinstance(raw_overlap, (int, float)):
            overlap_frames = max(0, min(45, int(round(raw_overlap))))
        elif tr_low and tr_low not in ("hard_cut", "none", "cut"):
            overlap_frames = 14
        else:
            overlap_frames = 0
        if idx > 0 and overlap_frames > 0:
            overlap_transition_count += 1

        visual_thread = str(beat.get("visual_thread") or "")
        compiled_micro: list[dict[str, Any]] = []
        raw_micros = beat.get("micro_beats")
        if isinstance(raw_micros, list):
            for mi, mb in enumerate(raw_micros):
                if not isinstance(mb, dict):
                    continue
                mb_id = _safe_ts_key(str(mb.get("id") or f"{ts_key}_m{mi + 1}"), f"m{mi + 1}")
                mb_anchor = _extract_inline_anchor(mb)
                if mb_anchor is not None:
                    mb_t = _resolve_anchor(
                        mb_anchor,
                        words,
                        segments,
                        pauses,
                        beats_s,
                        start_s + float(mb.get("offset_s", 0.0) or 0.0),
                        f"{raw_id}.micro_beats[{mi}]",
                        unresolved,
                        drops_s=drops_s,
                    )
                else:
                    mb_t = start_s + float(mb.get("offset_s", 0.0) or 0.0)
                mb_t = round(max(0.0, mb_t), 3)
                mb_frame = int(round(mb_t * fps))
                mb_label = str(mb.get("state_change") or mb.get("label") or "")
                compiled_micro.append(
                    {
                        "id": mb_id,
                        "time": mb_t,
                        "frame": mb_frame,
                        "stateChange": mb_label,
                    }
                )
                if mb_id not in compiled_cues:
                    compiled_cues[mb_id] = {"id": mb_id, "time": mb_t, "frame": mb_frame, "label": mb_label}
                mb_sfx = mb.get("sfx")
                mb_sfx_list = mb_sfx if isinstance(mb_sfx, list) else ([mb_sfx] if isinstance(mb_sfx, dict) else [])
                for msx in mb_sfx_list:
                    if isinstance(msx, dict) and (msx.get("synth") or msx.get("path")):
                        ev_mb: dict[str, Any] = {"start_s": mb_t}
                        for k in ("synth", "path", "duration_s", "pitch_scale", "brightness", "gain_db", "volume", "reverb", "seed"):
                            if msx.get(k) is not None:
                                ev_mb[k] = msx[k]
                        sfx_events.append(ev_mb)
        compiled_micro.sort(key=lambda m: m["time"])
        total_micro_beats += len(compiled_micro)

        world_pos_raw = beat.get("world_pos")
        world_stop: dict[str, Any] | None = None
        if isinstance(world_pos_raw, (list, tuple)) and len(world_pos_raw) >= 2:
            wx = float(world_pos_raw[0])
            wy = float(world_pos_raw[1])
            wz = float(world_pos_raw[2]) if len(world_pos_raw) >= 3 and isinstance(world_pos_raw[2], (int, float)) else 1.0
            world_stop = {
                "frame": frame_start,
                "focusX": round(wx, 2),
                "focusY": round(wy, 2),
                "zoom": round(max(0.1, wz), 3),
                "rotateDeg": 0.0,
                "holdFrames": 0,
            }
        elif isinstance(world_pos_raw, dict) and isinstance(world_pos_raw.get("x"), (int, float)) and isinstance(world_pos_raw.get("y"), (int, float)):
            hold_s = float(world_pos_raw.get("hold_s", 0.0) or 0.0)
            world_stop = {
                "frame": frame_start,
                "focusX": round(float(world_pos_raw["x"]), 2),
                "focusY": round(float(world_pos_raw["y"]), 2),
                "zoom": round(max(0.1, float(world_pos_raw.get("zoom", 1.0) or 1.0)), 3),
                "rotateDeg": round(float(world_pos_raw.get("rotate_deg", 0.0) or 0.0), 3),
                "holdFrames": max(0, int(round(hold_s * fps))),
            }
        if world_stop is not None:
            if isinstance(world_pos_raw, dict) and world_pos_raw.get("easing"):
                world_stop["easing"] = str(world_pos_raw["easing"])
            world_camera_stops.append(world_stop)

        compiled_beat: dict[str, Any] = {
            "id": ts_key,
            "index": idx,
            "start": start_s,
            "end": end_s,
            "duration": dur_s,
            "frameStart": frame_start,
            "frameEnd": frame_end,
            "durationFrames": frame_end - frame_start,
            "medium": medium,
            "intensity": float(beat["intensity"]) if isinstance(beat.get("intensity"), (int, float)) else 5.0,
            "shotScale": str(beat.get("shot_scale") or ""),
            "eyeTraceFrom": str(beat.get("eye_trace_from") or ""),
            "eyeTraceTo": str(beat.get("eye_trace_to") or ""),
            "stateChange": str(beat.get("state_change") or ""),
            "transitionIn": transition_in,
            "overlapFrames": overlap_frames,
            "visualThread": visual_thread,
            "microBeats": compiled_micro,
        }
        visual_role = str(beat.get("visual_role") or "").strip()
        if visual_role:
            compiled_beat["visualRole"] = visual_role
        if world_stop is not None:
            compiled_beat["worldPos"] = world_stop
        compiled_beats.append(compiled_beat)

        if thumbnail_time_s is None and beat.get("hero_thumbnail"):
            off = float(beat["hero_thumbnail_offset_s"]) if beat.get("hero_thumbnail_offset_s") is not None else dur_s * 0.5
            thumbnail_time_s = round(max(0.0, start_s + off), 3)

        # Unified SFX extraction
        raw_sfx = beat.get("sfx")
        sfx_items = raw_sfx if isinstance(raw_sfx, list) else ([raw_sfx] if isinstance(raw_sfx, dict) else [])
        for sfx_i, sfx in enumerate(sfx_items):
            if not isinstance(sfx, dict):
                continue
            if not sfx.get("synth") and not sfx.get("path"):
                continue
            sfx_anchor = _extract_inline_anchor(sfx)
            if sfx_anchor is not None:
                sfx_t = _resolve_anchor(
                    sfx_anchor,
                    words,
                    segments,
                    pauses,
                    beats_s,
                    start_s + float(sfx.get("offset_s", 0.0) or 0.0),
                    f"{raw_id}.sfx[{sfx_i}]",
                    unresolved,
                    drops_s=drops_s,
                )
            else:
                sfx_t = start_s + float(sfx.get("offset_s", 0.0) or 0.0)
            ev: dict[str, Any] = {"start_s": round(max(0.0, sfx_t), 3)}
            for k in ("synth", "path", "duration_s", "pitch_scale", "brightness", "gain_db", "volume", "reverb", "seed"):
                if sfx.get(k) is not None:
                    ev[k] = sfx[k]
            sfx_events.append(ev)

        # Unified clip_audio extraction
        raw_ca = beat.get("clip_audio")
        ca_items = raw_ca if isinstance(raw_ca, list) else ([raw_ca] if isinstance(raw_ca, dict) else [])
        for ca in ca_items:
            if not isinstance(ca, dict) or not ca.get("asset_path"):
                continue
            mode = str(ca.get("mode") or "ambient").lower()
            if mode not in ("ambient", "soundbite"):
                continue
            ca_start = max(0.0, start_s + float(ca.get("offset_s", ca.get("timeline_start_s", 0.0)) or 0.0))
            ca_dur = max(0.2, float(ca.get("duration_s", dur_s) or dur_s))
            ca_ev: dict[str, Any] = {
                "asset_path": str(ca["asset_path"]),
                "mode": mode,
                "timeline_start_s": round(ca_start, 3),
                "duration_s": round(ca_dur, 3),
                "trim_start_s": max(0.0, float(ca.get("trim_start_s", 0.0) or 0.0)),
                "volume": float(ca.get("volume", 1.0 if mode == "soundbite" else 0.2)),
                "j_cut_s": max(0.0, float(ca.get("j_cut_s", 0.0) or 0.0)),
                "l_cut_s": max(0.0, float(ca.get("l_cut_s", 0.0) or 0.0)),
            }
            clip_audio_events.append(ca_ev)

        # Unified music_cue extraction (when path is supplied)
        mc = beat.get("music_cue")
        if isinstance(mc, dict) and mc.get("path"):
            m_seg: dict[str, Any] = {
                "path": str(mc["path"]),
                "start_s": start_s,
                "end_s": end_s,
            }
            for k in ("music_offset_s", "target_gap_db", "gain_db", "fade_s", "volume"):
                if mc.get(k) is not None:
                    m_seg[k] = mc[k]
            music_segments.append(m_seg)

    # Top-level unified cues[] (Single-Clock: 1 word/beat/drop anchor drives BOTH _score.ts CUES and compiled SFX!)
    for c_idx, raw_cue in enumerate(choreo.get("cues") or []):
        if not isinstance(raw_cue, dict):
            continue
        cue_id = _safe_ts_key(str(raw_cue.get("id") or f"cue_{c_idx + 1:02d}"), f"cue_{c_idx + 1:02d}")
        c_anchor = _extract_inline_anchor(raw_cue)
        fallback_t = float(raw_cue.get("start_s", raw_cue.get("time_s", 0.0)) or 0.0)
        if c_anchor is not None:
            cue_t = _resolve_anchor(
                c_anchor,
                words,
                segments,
                pauses,
                beats_s,
                fallback_t,
                f"cues[{c_idx}]({cue_id})",
                unresolved,
                drops_s=drops_s,
            )
        else:
            cue_t = round(max(0.0, fallback_t), 3)
        cue_frame = int(round(cue_t * fps))
        cue_label = str(raw_cue.get("label") or raw_cue.get("state_change") or "")
        compiled_cues[cue_id] = {"id": cue_id, "time": cue_t, "frame": cue_frame, "label": cue_label}
        raw_csfx = raw_cue.get("sfx")
        csfx_items = raw_csfx if isinstance(raw_csfx, list) else ([raw_csfx] if isinstance(raw_csfx, dict) else [])
        for csx in csfx_items:
            if not isinstance(csx, dict) or (not csx.get("synth") and not csx.get("path")):
                continue
            ev_c: dict[str, Any] = {"start_s": round(max(0.0, cue_t + float(csx.get("offset_s", 0.0) or 0.0)), 3)}
            for k in ("synth", "path", "duration_s", "pitch_scale", "brightness", "gain_db", "volume", "reverb", "seed"):
                if csx.get(k) is not None:
                    ev_c[k] = csx[k]
            sfx_events.append(ev_c)

    # Also merge optional top-level sfx_events, music_segments, clip_audio_events & thumbnail_time_s/thumbnail_anchor
    if thumbnail_time_s is None:
        if choreo.get("thumbnail_anchor") is not None:
            thumbnail_time_s = _resolve_anchor(
                choreo.get("thumbnail_anchor"),
                words,
                segments,
                pauses,
                beats_s,
                float(choreo.get("thumbnail_time_s", 0.0) or 0.0)
                if isinstance(choreo.get("thumbnail_time_s"), (int, float))
                else 0.0,
                "thumbnail_anchor",
                unresolved,
                drops_s=drops_s,
            )
        elif isinstance(choreo.get("thumbnail_time_s"), dict):
            thumbnail_time_s = _resolve_anchor(
                choreo.get("thumbnail_time_s"),
                words,
                segments,
                pauses,
                beats_s,
                0.0,
                "thumbnail_time_s",
                unresolved,
                drops_s=drops_s,
            )
        elif isinstance(choreo.get("thumbnail_time_s"), (int, float)):
            thumbnail_time_s = round(max(0.0, float(choreo["thumbnail_time_s"])), 3)

    for s_idx, raw_top_sfx in enumerate(choreo.get("sfx_events") or []):
        if not isinstance(raw_top_sfx, dict):
            continue
        if not raw_top_sfx.get("synth") and not raw_top_sfx.get("path"):
            continue
        top_anchor = _extract_inline_anchor(raw_top_sfx)
        if top_anchor is not None:
            ev_t = _resolve_anchor(
                top_anchor,
                words,
                segments,
                pauses,
                beats_s,
                float(raw_top_sfx.get("start_s", 0.0) or 0.0),
                f"sfx_events[{s_idx}]",
                unresolved,
                drops_s=drops_s,
            )
        else:
            ev_t = round(max(0.0, float(raw_top_sfx.get("start_s", 0.0) or 0.0)), 3)
        ev_top: dict[str, Any] = {"start_s": ev_t}
        for k in ("synth", "path", "duration_s", "pitch_scale", "brightness", "gain_db", "volume", "reverb", "seed"):
            if raw_top_sfx.get(k) is not None:
                ev_top[k] = raw_top_sfx[k]
        sfx_events.append(ev_top)
        if raw_top_sfx.get("id"):
            sfx_cid = _safe_ts_key(str(raw_top_sfx["id"]), f"sfx_{s_idx + 1:02d}")
            if sfx_cid not in compiled_cues:
                compiled_cues[sfx_cid] = {
                    "id": sfx_cid,
                    "time": ev_t,
                    "frame": int(round(ev_t * fps)),
                    "label": str(raw_top_sfx.get("label") or raw_top_sfx.get("word") or ""),
                }

    for m_idx, raw_top_ms in enumerate(choreo.get("music_segments") or []):
        if not isinstance(raw_top_ms, dict) or not raw_top_ms.get("path"):
            continue
        ms_out = dict(raw_top_ms)
        if ms_out.get("start_anchor") is not None:
            ms_out["start_s"] = _resolve_anchor(
                ms_out.pop("start_anchor"),
                words,
                segments,
                pauses,
                beats_s,
                float(ms_out.get("start_s", 0.0) or 0.0),
                f"music_segments[{m_idx}].start_anchor",
                unresolved,
                drops_s=drops_s,
            )
        if ms_out.get("end_anchor") is not None:
            ms_out["end_s"] = _resolve_anchor(
                ms_out.pop("end_anchor"),
                words,
                segments,
                pauses,
                beats_s,
                float(ms_out.get("end_s", total_duration_s) or total_duration_s),
                f"music_segments[{m_idx}].end_anchor",
                unresolved,
                drops_s=drops_s,
            )
        music_segments.append(ms_out)
    for raw_top_ca in choreo.get("clip_audio_events") or []:
        if isinstance(raw_top_ca, dict) and raw_top_ca.get("asset_path"):
            clip_audio_events.append(dict(raw_top_ca))

    silence_windows: list[dict[str, Any]] = []
    for sw_idx, raw_sw in enumerate(choreo.get("silence_windows") or []):
        if not isinstance(raw_sw, dict):
            continue
        sw_out = dict(raw_sw)
        if sw_out.get("start_anchor") is not None:
            sw_out["start_s"] = _resolve_anchor(
                sw_out.pop("start_anchor"),
                words,
                segments,
                pauses,
                beats_s,
                float(sw_out.get("start_s", 0.0) or 0.0),
                f"silence_windows[{sw_idx}].start_anchor",
                unresolved,
                drops_s=drops_s,
            )
        if sw_out.get("end_anchor") is not None:
            sw_out["end_s"] = _resolve_anchor(
                sw_out.pop("end_anchor"),
                words,
                segments,
                pauses,
                beats_s,
                float(sw_out.get("end_s", 0.0) or 0.0),
                f"silence_windows[{sw_idx}].end_anchor",
                unresolved,
                drops_s=drops_s,
            )
        try:
            if float(sw_out.get("end_s", 0.0)) > float(sw_out.get("start_s", 0.0)):
                silence_windows.append(sw_out)
        except (TypeError, ValueError):
            pass

    final_dur_s = round(max([total_duration_s] + [b["end"] for b in compiled_beats] + [0.0]), 3)
    total_frames = max(1, int(round(final_dur_s * fps)))
    symbol_ledger = choreo.get("symbol_ledger") if isinstance(choreo.get("symbol_ledger"), dict) else {}

    mix_payload = {
        "schema_version": "1.0",
        "fps": fps,
        "duration_s": final_dur_s,
        "sfx_events": sfx_events,
        "clip_audio_events": clip_audio_events,
        "music_segments": music_segments,
        "silence_windows": silence_windows,
        "thumbnail_time_s": thumbnail_time_s,
        "unresolved_anchors": unresolved,
    }
    audio_dir = pdir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    mix_path = audio_dir / "compiled_mix_cues.json"
    mix_path.write_text(json.dumps(mix_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    beats_map_entries = ",\n".join(
        f"  {json.dumps(b['id'])}: {json.dumps(b, ensure_ascii=False)}" for b in compiled_beats
    )
    cues_map_entries = ",\n".join(
        f"  {json.dumps(cid)}: {json.dumps(cobj, ensure_ascii=False)}" for cid, cobj in compiled_cues.items()
    )
    ts_src = f"""// Auto-generated by OneAll Studio v13.3 Single-Clock Unified Cue-Graph Compiler. Do not edit manually.
export interface ScoreCue {{
  readonly id: string;
  readonly time: number;
  readonly frame: number;
  readonly label: string;
}}

export interface ScoreMicroBeat {{
  readonly id: string;
  readonly time: number;
  readonly frame: number;
  readonly stateChange: string;
}}

export interface ScoreWorldPos {{
  readonly frame: number;
  readonly focusX: number;
  readonly focusY: number;
  readonly zoom: number;
  readonly rotateDeg: number;
  readonly holdFrames: number;
  readonly easing?: string;
}}

export interface ScoreBeat {{
  readonly id: string;
  readonly index: number;
  readonly start: number;
  readonly end: number;
  readonly duration: number;
  readonly frameStart: number;
  readonly frameEnd: number;
  readonly durationFrames: number;
  readonly medium: string;
  readonly intensity: number;
  readonly shotScale: string;
  readonly eyeTraceFrom: string;
  readonly eyeTraceTo: string;
  readonly stateChange: string;
  readonly transitionIn: string;
  readonly overlapFrames: number;
  readonly visualThread: string;
  readonly visualRole?: string;
  readonly microBeats: readonly ScoreMicroBeat[];
  readonly worldPos?: ScoreWorldPos;
}}

export const SCORE_FPS: number = {fps};
export const SCORE_DURATION_S: number = {final_dur_s};
export const SCORE_TOTAL_FRAMES: number = {total_frames};
export const SYMBOL_LEDGER: Record<string, string> = {json.dumps(symbol_ledger, ensure_ascii=False)};

export const BEATS: Record<string, ScoreBeat> = {{
{beats_map_entries}
}};

export const CUES: Record<string, ScoreCue> = {{
{cues_map_entries}
}};

export const BEAT_LIST: readonly ScoreBeat[] = {json.dumps(compiled_beats, ensure_ascii=False)};

export const WORLD_CAMERA_STOPS: readonly ScoreWorldPos[] = {json.dumps(world_camera_stops, ensure_ascii=False)};

export function cueFrame(id: string, fallbackFrame = 0): number {{
  const c = CUES[id];
  return c ? c.frame : fallbackFrame;
}}

export function cueProgress(globalFrame: number, id: string, rampFrames = 12): number {{
  const c = CUES[id];
  if (!c) return 0;
  const span = Math.max(1, rampFrames);
  return Math.max(0, Math.min(1, (globalFrame - c.frame) / span));
}}

export function cueActive(globalFrame: number, id: string): boolean {{
  const c = CUES[id];
  return c ? globalFrame >= c.frame : false;
}}

export function beatProgress(beat: ScoreBeat, frame: number): number {{
  const span = Math.max(1, beat.frameEnd - beat.frameStart);
  return Math.max(0, Math.min(1, (frame - beat.frameStart) / span));
}}

export function beatActive(beat: ScoreBeat, frame: number): boolean {{
  return frame >= beat.frameStart && frame < beat.frameEnd;
}}

export function beatLocalFrame(beat: ScoreBeat, frame: number): number {{
  return Math.max(0, frame - beat.frameStart);
}}

export function activeBeatAt(frame: number): ScoreBeat | null {{
  for (let i = 0; i < BEAT_LIST.length; i++) {{
    const b = BEAT_LIST[i];
    if (frame >= b.frameStart && frame < b.frameEnd) return b;
  }}
  return BEAT_LIST.length > 0 ? BEAT_LIST[BEAT_LIST.length - 1] : null;
}}

export function activeBeatsWithOverlap(frame: number): ScoreBeat[] {{
  return BEAT_LIST.filter((b) => {{
    const lead = Math.max(0, b.overlapFrames || 0);
    return frame >= b.frameStart - lead && frame < b.frameEnd;
  }});
}}

export function stepProgress(beat: ScoreBeat, stepId: string, frame: number, rampFrames = 14): number {{
  const mb = beat.microBeats.find((m) => m.id === stepId);
  if (!mb) return 0;
  const span = Math.max(1, rampFrames);
  return Math.max(0, Math.min(1, (frame - mb.frame) / span));
}}

export function activeStepId(beat: ScoreBeat, frame: number): string | null {{
  let active: string | null = null;
  for (let i = 0; i < beat.microBeats.length; i++) {{
    const mb = beat.microBeats[i];
    if (frame >= mb.frame) active = mb.id;
  }}
  return active;
}}
"""
    scenes_dir = pdir / "scenes_src"
    scenes_dir.mkdir(parents=True, exist_ok=True)
    score_path = scenes_dir / "_score.ts"
    score_path.write_text(ts_src, encoding="utf-8")

    return {
        "score_file": "scenes_src/_score.ts",
        "mix_cues_file": "audio/compiled_mix_cues.json",
        "fps": fps,
        "duration_s": final_dur_s,
        "total_frames": total_frames,
        "beat_count": len(compiled_beats),
        "cue_count": len(compiled_cues),
        "world_camera_stop_count": len(world_camera_stops),
        "micro_beat_count": total_micro_beats,
        "overlap_transition_count": overlap_transition_count,
        "sfx_count": len(sfx_events),
        "clip_audio_count": len(clip_audio_events),
        "music_segment_count": len(music_segments),
        "thumbnail_time_s": thumbnail_time_s,
        "max_beat_gap_s": max_beat_gap_s,
        "medium_mix": medium_mix,
        "unresolved_anchors": unresolved,
    }
