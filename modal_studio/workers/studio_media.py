"""studio-media worker: 100% Torch-Free Python 3.12 audio, mastering, ingest & QC."""

from __future__ import annotations

import base64
import importlib.util
import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from modal_studio.config import BRAIN_MOUNT, PROJECTS_MOUNT, estimate_cost_usd
from modal_studio.engines import (
    asset_passport,
    choreography,
    mastering,
    net_safety,
    provider_router,
    qc_gate,
    vision_edit,
    workspace,
)
from modal_studio.r2_storage import download_file, upload_file


def _to_plain_json(obj: Any) -> Any:
    """Strip non-stdlib subclasses (e.g. lxml strings from ddgs) before Modal pickle IPC."""
    return json.loads(json.dumps(obj, ensure_ascii=False, default=str))




def _assert_torch_free() -> None:
    forbidden = [
        pkg for pkg in ("torch", "torchaudio") if importlib.util.find_spec(pkg) is not None
    ]
    if forbidden:
        raise RuntimeError(f"studio-media violated 100% Torch-Free invariant: found {forbidden}")


def _resolve_project_file(pdir: Path, raw_path: str) -> Path:
    """Resolve a user-supplied project-relative path strictly inside pdir (never allow external absolute paths)."""
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        raise ValueError("File path is empty.")
    if cleaned.startswith(("/", "\\")) or Path(cleaned).is_absolute():
        raise ValueError(f"Path must be project-relative (not absolute): {cleaned}")
    return workspace.safe_resolve(pdir, cleaned)


def _detect_native_synced_captions(pdir: Path) -> bool:
    """Return True if any non-helper TSX file under scenes_src/ renders native <SyncedCaptions>."""
    scenes_dir = pdir / "scenes_src"
    if not scenes_dir.exists():
        return False
    for tsx in sorted(scenes_dir.rglob("*.tsx")):
        try:
            txt = tsx.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for line in txt.splitlines():
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*"):
                continue
            if "<SyncedCaptions" in stripped:
                return True
    return False


_MIX_OVERRIDE_KEYS = (
    "music_segments",
    "sfx_events",
    "music_target_gap_db",
    "music_start_s",
    "silence_windows",
    "music_balance_mode",
    "target_lufs",
    "music_fade_out_s",
    "seamless_loop",
)


def _should_reuse_premixed_wav(
    pdir: Path,
    premixed_wav: Path,
    args: dict[str, Any],
) -> tuple[bool, str]:
    """Reuse audio/master_mix.wav only when no mix override was supplied AND it is newer than all audio sources."""
    if not premixed_wav.exists():
        return False, "missing"
    for k in _MIX_OVERRIDE_KEYS:
        if args.get(k) is not None:
            return False, f"override:{k}"
    try:
        mix_mtime = premixed_wav.stat().st_mtime
    except OSError:
        return False, "stat_failed"
    audio_dir = pdir / "audio"
    source_candidates = (
        audio_dir / "voice_enhanced.wav",
        audio_dir / "narration.wav",
        audio_dir / "voice_raw.wav",
        audio_dir / "compiled_mix_cues.json",
        audio_dir / "sfx_events.json",
        pdir / "choreography.json",
    )
    for src_fp in source_candidates:
        if src_fp.exists():
            try:
                if src_fp.stat().st_mtime > mix_mtime + 0.01:
                    return False, f"stale_vs:{src_fp.name}"
            except OSError:
                continue
    return True, "fresh"




def media_audio_pipeline(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    audio_dir = pdir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    from modal_studio.config import resolve_tts_engine

    action = str(args.get("action", "full_audio_pipeline"))
    script = str(args.get("script") or "").strip()
    display_script = str(args.get("display_script") or "").strip() or None
    voice = args.get("voice")
    raw_lang = args.get("lang")
    engine = resolve_tts_engine(args.get("engine"), voice=str(voice or ""), lang=str(raw_lang or ""))
    segments = args.get("segments") if isinstance(args.get("segments"), list) else None
    ref_audio_path = args.get("ref_audio_path")
    ref_text = args.get("ref_text")
    speed = float(args.get("speed", 1.0) or 1.0)
    lang = str(raw_lang or "en-us")
    return_audio_preview = bool(args.get("return_audio_preview", False))
    target_duration_s = args.get("target_duration_s")
    voice_raw = audio_dir / "voice_raw.wav"
    voice_enh = audio_dir / "voice_enhanced.wav"
    narration_wav = audio_dir / "narration.wav"
    ts_json = audio_dir / "word_timestamps.json"
    beats_json = audio_dir / "beats.json"
    cache_root = Path(BRAIN_MOUNT) / "cache"
    result: dict[str, Any] = {"action": action}
    media_out: list[dict[str, Any]] = []
    segments_meta: list[dict[str, Any]] | None = None

    if action == "list_voices":
        from modal_studio.config import VOICE_PRESETS

        return {
            "ok": True,
            "status": "done",
            "summary": "Returned available VieNeu & Kokoro voice presets.",
            "data": {"voices": VOICE_PRESETS},
        }

    if action in ("tts", "full_audio_pipeline"):
        try:
            if segments:
                sanitized_segments: list[dict[str, Any]] = []
                for seg in segments:
                    if isinstance(seg, dict) and seg.get("ref_audio_path"):
                        seg_copy = dict(seg)
                        raw_ref = str(seg_copy["ref_audio_path"]).strip()
                        if Path(raw_ref).is_absolute():
                            raise ValueError("ref_audio_path must be a project-relative path.")
                        seg_copy["ref_audio_path"] = str(workspace.safe_resolve(pdir, raw_ref))
                        sanitized_segments.append(seg_copy)
                    else:
                        sanitized_segments.append(seg)
                seg_res = mastering.generate_segmented_tts(
                    segments=sanitized_segments,
                    out_wav=voice_raw,
                    cache_root=cache_root,
                    default_engine=engine,
                    default_voice=str(voice) if voice else None,
                )
                result["tts"] = seg_res
                segments_meta = seg_res.get("segments_meta")
                if segments_meta:
                    (audio_dir / "segments_meta.json").write_text(
                        json.dumps(segments_meta, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                if not display_script:
                    display_script = seg_res.get("display_script") or None
            else:
                if not script:
                    return {
                        "ok": False,
                        "status": "failed",
                        "error_code": "MISSING_SCRIPT",
                        "summary": "Missing `script` (or `segments`) for TTS.",
                        "next_step_hint": "Pass `script` (single narrator) or `segments` (multi-speaker / clip_pause).",
                    }
                resolved_ref = None
                if ref_audio_path:
                    raw_ref = str(ref_audio_path).strip()
                    if Path(raw_ref).is_absolute():
                        raise ValueError("ref_audio_path must be a project-relative path.")
                    resolved_ref = str(workspace.safe_resolve(pdir, raw_ref))
                result["tts"] = mastering.generate_tts(
                    text=script,
                    engine=engine,
                    voice=str(voice) if voice else None,
                    out_wav=voice_raw,
                    cache_root=cache_root,
                    ref_audio_path=resolved_ref,
                    ref_text=str(ref_text) if ref_text else None,
                    speed=speed,
                    lang=lang,
                )
            mastering.enhance_dialogue(voice_raw, voice_enh)
            result["enhanced"] = str(voice_enh)
        except ValueError as exc:
            return {
                "ok": False,
                "status": "failed",
                "error_code": "INVALID_TTS_PARAMS",
                "summary": str(exc),
                "next_step_hint": "Use engine='vieneu' or engine='kokoro' (call action='list_voices' to inspect presets).",
            }

    if action == "denoise_and_enhance":
        raw_src = args.get("audio_path")
        src = _resolve_project_file(pdir, str(raw_src)) if raw_src else voice_raw
        df_tmp = audio_dir / "_df_denoised.wav"
        df_res = vision_edit.denoise_deepfilternet(src, df_tmp)
        mastering.enhance_dialogue(df_tmp if df_tmp.exists() else src, voice_enh)
        df_tmp.unlink(missing_ok=True)
        result["denoise_engine"] = df_res.get("engine")
        result["enhanced"] = str(voice_enh)

    if action == "cut_silences":
        raw_src = args.get("audio_path")
        src = _resolve_project_file(pdir, str(raw_src)) if raw_src else (voice_enh if voice_enh.exists() else voice_raw)
        out_cut = (
            audio_dir / "voice_trimmed.wav"
            if src.suffix.lower() in (".wav", ".mp3", ".m4a")
            else pdir / "assets" / f"{src.stem}_trimmed.mp4"
        )
        result["cut_silences"] = vision_edit.cut_silences_smart(src, out_cut)

    if action == "lip_sync_visemes":
        raw_src = args.get("audio_path")
        src = _resolve_project_file(pdir, str(raw_src)) if raw_src else (voice_enh if voice_enh.exists() else voice_raw)
        visemes_json = audio_dir / "visemes.json"
        result["lip_sync"] = vision_edit.generate_lip_sync_visemes(src, visemes_json)

    if action in ("align_whisper", "full_audio_pipeline"):
        raw_src = args.get("audio_path")
        if raw_src and action == "align_whisper":
            src = _resolve_project_file(pdir, str(raw_src))
        else:
            src = (
                voice_enh
                if voice_enh.exists()
                else (narration_wav if narration_wav.exists() else voice_raw)
            )
        # Preserve per-segment alignment & display_script when re-running align_whisper standalone.
        if segments_meta is None and not raw_src:
            seg_meta_file = audio_dir / "segments_meta.json"
            if seg_meta_file.exists():
                try:
                    loaded_sm = json.loads(seg_meta_file.read_text(encoding="utf-8"))
                    if isinstance(loaded_sm, list) and loaded_sm:
                        segments_meta = [s for s in loaded_sm if isinstance(s, dict)]
                except Exception:
                    pass
        if src.exists():
            cache_dir = cache_root / "whisper"
            whisper_model = str(args.get("whisper_model") or "small")
            prompt_text = (display_script or script or "").strip() or None
            aligned = mastering.align_whisper(
                src,
                ts_json,
                cache_dir=cache_dir,
                model_size=whisper_model,
                initial_prompt=prompt_text,
                segments_meta=segments_meta,
                reference_script=prompt_text,
            )
            result["whisper_model"] = whisper_model
            result["word_count"] = len(aligned["words"])
            result["language"] = aligned["language"]
            result["script_reconciled"] = bool(aligned.get("script_reconciled", False))
            if aligned.get("repaired_segments"):
                result["repaired_segments"] = int(aligned["repaired_segments"])
            if segments_meta:
                result["segments_meta"] = segments_meta
        elif action == "align_whisper":
            return {
                "ok": False,
                "status": "failed",
                "error_code": "AUDIO_NOT_FOUND",
                "summary": f"align_whisper source not found: {src}",
                "next_step_hint": "Pass `audio_path` pointing to any existing .wav/.mp3/.mp4 inside the project.",
            }

    if action in ("detect_beats_and_drops", "full_audio_pipeline"):
        raw_src = args.get("audio_path")
        if raw_src:
            src = _resolve_project_file(pdir, str(raw_src))
        else:
            src = voice_enh if voice_enh.exists() else voice_raw
        if src.exists():
            beats = mastering.detect_beats_and_drops(
                src,
                beats_json,
                target_duration_s=float(target_duration_s) if target_duration_s is not None else None,
            )
            result["bpm"] = beats["bpm"]
            result["drop_count"] = len(beats["drops"])
            result["best_start_s"] = beats.get("best_start_s")
            result["vocal_warning"] = beats.get("vocal_warning")
            result["rhythmic_clarity"] = beats.get("rhythmic_clarity")
            result["drone_warning"] = beats.get("drone_warning")
            result["spectral_centroid_hz"] = beats.get("spectral_centroid_hz")
            result["spectral_brightness"] = beats.get("spectral_brightness")
            result["tempo_feel"] = beats.get("tempo_feel")
            result["dynamic_range_db"] = beats.get("dynamic_range_db")
            result["estimated_rms_db"] = beats.get("estimated_rms_db")
            result["energy_profile"] = beats.get("energy_profile")
        elif action == "detect_beats_and_drops":
            return {
                "ok": False,
                "status": "failed",
                "error_code": "AUDIO_NOT_FOUND",
                "summary": f"detect_beats_and_drops source not found: {src}",
                "next_step_hint": "Ingest audio/music.mp3 first or pass an explicit `audio_path`.",
            }

    if action == "synth_sfx":
        import re as _re

        kind = str(args.get("voice") or "whoosh_air").strip().lower()
        safe_kind = _re.sub(r"[^a-z0-9_-]", "_", kind)[:32] or "sfx"
        out_sfx = audio_dir / f"sfx_{safe_kind}.wav"
        dur_req = float(args["duration_s"]) if args.get("duration_s") is not None else None
        pitch_req = float(args.get("pitch_scale", 1.0) or 1.0)
        bright_req = float(args["brightness"]) if args.get("brightness") is not None else 0.5
        rev_req = float(args["reverb"]) if args.get("reverb") is not None else 0.15
        seed_req = int(args["seed"]) if args.get("seed") is not None else None
        mastering.synth_sfx(
            kind,
            out_sfx,
            duration_s=dur_req,
            pitch_scale=pitch_req,
            brightness=bright_req,
            seed=seed_req,
            reverb=rev_req,
        )
        result["sfx_kind"] = kind
        result["sfx_path"] = str(out_sfx)
        result["rel_path"] = out_sfx.relative_to(pdir).as_posix()
        result["duration_s"] = round(mastering._probe_video_duration(out_sfx), 3)

    if action == "mix_master_audio":
        from modal_studio.config import DELIVERY_PROFILES, infer_default_profile_and_safe_zone
        from modal_studio.workers.studio_visual import (
            _extract_single_clip_audio,
            _normalize_clip_audio_entries,
        )

        sb_file = pdir / "storyboard.json"
        sb = json.loads(sb_file.read_text(encoding="utf-8")) if sb_file.exists() else {}
        profile, _ = infer_default_profile_and_safe_zone(sb, delivery_profile=args.get("delivery_profile"))
        prof_cfg = DELIVERY_PROFILES.get(profile, DELIVERY_PROFILES["social_9x16"])
        lufs_target = (
            float(args["target_lufs"])
            if args.get("target_lufs") is not None
            else float(prof_cfg["target_lufs"])
        )

        # Resolve dialogue audio (supports VieNeu/Kokoro enhanced, raw, or external narration.wav)
        dialogue_in: Path | None = None
        if args.get("audio_path"):
            cand_d = _resolve_project_file(pdir, str(args["audio_path"]))
            if cand_d.exists():
                dialogue_in = cand_d
        if dialogue_in is None:
            for cand_v in (voice_enh, narration_wav, voice_raw):
                if cand_v.exists():
                    dialogue_in = cand_v
                    break

        # Load compiled mix cues if choreography.json was compiled
        compiled_cues: dict[str, Any] = {}
        cc_file = audio_dir / "compiled_mix_cues.json"
        if cc_file.exists():
            try:
                loaded_cc = json.loads(cc_file.read_text(encoding="utf-8"))
                if isinstance(loaded_cc, dict):
                    compiled_cues = loaded_cc
            except Exception:
                compiled_cues = {}

        # Music & music_segments
        music_cand = audio_dir / "music.mp3"
        if not music_cand.exists():
            music_cand = audio_dir / "music.wav"
        music_path = music_cand if music_cand.exists() else None
        music_segments: list[dict[str, Any]] = []
        raw_msegs = args.get("music_segments")
        if raw_msegs is None and isinstance(compiled_cues.get("music_segments"), list):
            raw_msegs = compiled_cues["music_segments"]
        if isinstance(raw_msegs, list):
            for seg in raw_msegs:
                if not isinstance(seg, dict) or not seg.get("path"):
                    continue
                try:
                    res_m = _resolve_sfx_path(str(seg["path"]), pdir)
                except ValueError:
                    res_m = None
                if res_m is not None:
                    music_segments.append({**seg, "path": str(res_m)})

        # SFX events (inline > sfx_events.json > compiled_mix_cues.json)
        import re as _re_mix

        sfx_events: list[dict[str, Any]] = []
        unmatched_sfx_warnings: list[str] = []
        raw_sfx_list: list[Any] = []
        if isinstance(args.get("sfx_events"), list):
            raw_sfx_list = args["sfx_events"]
        elif (audio_dir / "sfx_events.json").exists():
            try:
                loaded_sfx = json.loads((audio_dir / "sfx_events.json").read_text(encoding="utf-8"))
                if isinstance(loaded_sfx, list):
                    raw_sfx_list = loaded_sfx
            except Exception:
                raw_sfx_list = []
        elif (pdir / "sfx_events.json").exists():
            try:
                loaded_sfx = json.loads((pdir / "sfx_events.json").read_text(encoding="utf-8"))
                if isinstance(loaded_sfx, list):
                    raw_sfx_list = loaded_sfx
            except Exception:
                raw_sfx_list = []
        elif isinstance(compiled_cues.get("sfx_events"), list):
            raw_sfx_list = compiled_cues["sfx_events"]

        synth_dir = audio_dir / "_synth_sfx"
        for idx_sfx, ev in enumerate(raw_sfx_list):
            if not isinstance(ev, dict):
                continue
            sk = str(ev.get("synth") or "").strip().lower()
            if sk and not ev.get("path"):
                resolved_sk, matched_sk = mastering.resolve_synth_sfx_kind(sk)
                if not matched_sk:
                    unmatched_sfx_warnings.append(sk)
                safe_k = _re_mix.sub(r"[^a-z0-9_-]", "_", resolved_sk)[:24] or "sfx"
                out_wav = synth_dir / f"cue_{idx_sfx:02d}_{safe_k}.wav"
                try:
                    mastering.synth_sfx(
                        resolved_sk,
                        out_wav,
                        duration_s=float(ev["duration_s"]) if ev.get("duration_s") is not None else None,
                        pitch_scale=float(ev.get("pitch_scale", 1.0) or 1.0),
                        brightness=float(ev["brightness"]) if ev.get("brightness") is not None else 0.5,
                        seed=int(ev["seed"]) if ev.get("seed") is not None else (idx_sfx + 17),
                        reverb=float(ev["reverb"]) if ev.get("reverb") is not None else 0.15,
                    )
                    cue_ev = {**ev, "path": str(out_wav)}
                    if cue_ev.get("gain_db") is None and cue_ev.get("volume") is None:
                        cue_ev["gain_db"] = -18.0
                    sfx_events.append(cue_ev)
                except Exception:
                    continue
            elif ev.get("path"):
                try:
                    resolved = _resolve_sfx_path(str(ev["path"]), pdir)
                except ValueError:
                    resolved = None
                if resolved is not None:
                    sfx_events.append({**ev, "path": str(resolved)})

        # Clip audio tracks from storyboard + compiled_mix_cues
        clip_audio_tracks: list[dict[str, Any]] = []
        cursor_s = 0.0
        for idx, sc in enumerate(sb.get("scenes") or [], start=1):
            if not isinstance(sc, dict):
                continue
            sid = str(sc.get("id", f"scene_{idx:02d}"))
            sc_dur = max(0.5, float(sc.get("duration_s", 3.0) or 3.0))
            entries = _normalize_clip_audio_entries(sc)
            is_list = isinstance((sc.get("audio") or {}).get("clip_audio") or sc.get("clip_audio"), list)
            vis = sc.get("visual") or {}
            for k, ca in enumerate(entries):
                mode = str(ca.get("mode") or "ambient").lower()
                wav_p = audio_dir / (f"clip_{sid}_{k:02d}.wav" if is_list else f"clip_{sid}.wav")
                if not wav_p.exists():
                    built = _extract_single_clip_audio(pdir, ca, vis, sc_dur, wav_p)
                    if built is None:
                        continue
                rel_off = float(ca.get("timeline_start_s", 0.0) or 0.0)
                clip_audio_tracks.append(
                    {
                        "scene_id": f"{sid}_{k:02d}" if is_list else sid,
                        "path": str(wav_p),
                        "mode": mode,
                        "start_s": cursor_s + max(0.0, rel_off),
                        "volume": float(ca.get("volume", 1.0 if mode == "soundbite" else 0.2)),
                        "j_cut_s": float(ca.get("j_cut_s", 0.0) or 0.0),
                        "l_cut_s": float(ca.get("l_cut_s", 0.0) or 0.0),
                    }
                )
            cursor_s += sc_dur
        for k, ce in enumerate((sb.get("clip_audio_events") or []) + (compiled_cues.get("clip_audio_events") or [])):
            if not isinstance(ce, dict):
                continue
            mode = str(ce.get("mode") or "ambient").lower()
            if mode not in ("ambient", "soundbite"):
                continue
            wav_p = audio_dir / f"clip_ev_{k:02d}.wav"
            if not wav_p.exists():
                built = _extract_single_clip_audio(pdir, ce, {}, float(ce.get("duration_s", 3.0) or 3.0), wav_p)
                if built is None:
                    continue
            clip_audio_tracks.append(
                {
                    "scene_id": f"ev_{k:02d}",
                    "path": str(wav_p),
                    "mode": mode,
                    "start_s": max(0.0, float(ce.get("timeline_start_s", 0.0) or 0.0)),
                    "volume": float(ce.get("volume", 1.0 if mode == "soundbite" else 0.2)),
                    "j_cut_s": float(ce.get("j_cut_s", 0.0) or 0.0),
                    "l_cut_s": float(ce.get("l_cut_s", 0.0) or 0.0),
                }
            )

        dur_candidates = [0.0]
        if target_duration_s is not None:
            dur_candidates.append(float(target_duration_s))
        if cursor_s > 0.0:
            dur_candidates.append(cursor_s)
        if dialogue_in is not None:
            dur_candidates.append(mastering._probe_video_duration(dialogue_in))
        if music_segments:
            dur_candidates.extend(float(m.get("end_s", 0.0) or 0.0) for m in music_segments)
        mix_dur_s = max(1.0, max(dur_candidates))

        room_tone = audio_dir / "room_tone.wav"
        raw_mix_wav = audio_dir / "_pre_master_mix.wav"
        master_mix_wav = audio_dir / "master_mix.wav"
        silence_windows = args.get("silence_windows")
        if silence_windows is None and isinstance(compiled_cues.get("silence_windows"), list):
            silence_windows = compiled_cues["silence_windows"]
        mix_tel: dict[str, Any] = {}
        mixed = mastering.mix_four_layers(
            dialogue_wav=dialogue_in,
            out_wav=raw_mix_wav,
            music_path=music_path,
            sfx_events=sfx_events,
            room_tone_path=room_tone if room_tone.exists() else None,
            target_duration_s=mix_dur_s,
            music_start_s=float(args.get("music_start_s", 0.0) or 0.0),
            music_fade_out_s=float(
                args.get("music_fade_out_s", 1.5) if args.get("music_fade_out_s") is not None else 1.5
            ),
            seamless_loop=bool(args.get("seamless_loop", False)),
            clip_audio_tracks=clip_audio_tracks,
            music_segments=music_segments or None,
            music_balance_mode=str(args.get("music_balance_mode") or sb.get("music_balance_mode") or "underscore"),
            music_target_gap_db=(
                float(args["music_target_gap_db"]) if args.get("music_target_gap_db") is not None else None
            ),
            silence_windows=silence_windows if isinstance(silence_windows, list) else None,
            telemetry_out=mix_tel,
        )
        ln_stats = mastering.two_pass_loudnorm(
            mixed, master_mix_wav, target_lufs=lufs_target, tp=float(prof_cfg["true_peak_max"])
        )
        raw_mix_wav.unlink(missing_ok=True)
        ebur_proc = subprocess.run(
            ["ffmpeg", "-nostats", "-i", str(master_mix_wav), "-af", "ebur128=peak=true", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        meas_lufs, meas_tp = qc_gate._parse_ebur128(ebur_proc.stderr or "")
        if meas_lufs is None:
            meas_lufs = mastering.measure_audio_lufs(master_mix_wav)
        mix_tel["target_lufs"] = lufs_target
        qc_dir = pdir / "qc_reports"
        qc_dir.mkdir(exist_ok=True)
        (qc_dir / "mix_telemetry.json").write_text(
            json.dumps(mix_tel, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        chart_path, chart_b64 = qc_gate.generate_audio_chart(
            master_mix_wav,
            qc_dir / "audio_chart.jpg",
            {"integrated_lufs": meas_lufs, "true_peak_dbtp": meas_tp},
        )
        chart_entry: dict[str, Any] = {
            "inline_base64": chart_b64,
            "mime_type": "image/jpeg",
            "label": "audio_chart",
        }
        try:
            r2_chart = f"outputs/{project_id}/qc/audio_chart.jpg"
            upload_file(r2_chart, chart_path, "image/jpeg")
            chart_entry["r2_key"] = r2_chart
        except Exception:
            pass
        media_out.append(chart_entry)
        result.update(
            {
                "master_mix_path": "audio/master_mix.wav",
                "duration_s": round(mastering._probe_video_duration(master_mix_wav), 3),
                "integrated_lufs": meas_lufs,
                "true_peak_dbtp": meas_tp,
                "loudnorm": ln_stats,
                "audio_balance": mix_tel,
                "sfx_count": len(sfx_events),
                "unmatched_sfx_warnings": unmatched_sfx_warnings,
                "music_segments_count": len(music_segments),
                "clip_audio_count": len(clip_audio_tracks),
            }
        )

    if return_audio_preview:
        preview_src = None
        if action == "mix_master_audio" and (audio_dir / "master_mix.wav").exists():
            preview_src = audio_dir / "master_mix.wav"
        elif args.get("audio_path"):
            preview_src = _resolve_project_file(pdir, str(args["audio_path"]))
        elif voice_enh.exists():
            preview_src = voice_enh
        elif narration_wav.exists():
            preview_src = narration_wav
        elif voice_raw.exists():
            preview_src = voice_raw
        if preview_src is not None and preview_src.exists():
            prev_mp3 = audio_dir / "_preview_15s.mp3"
            raw_prev_start = args.get("preview_start_s")
            prev_start = (
                max(0.0, float(raw_prev_start))
                if raw_prev_start is not None
                else float(result.get("best_start_s") or 0.0)
            )
            mastering.make_audio_preview_mp3(preview_src, prev_mp3, max_s=15.0, start_s=prev_start)
            result["preview_start_s"] = round(prev_start, 2)
            media_out.append(
                {
                    "inline_base64": base64.b64encode(prev_mp3.read_bytes()).decode("ascii"),
                    "mime_type": "audio/mpeg",
                    "label": "audio_preview_15s",
                }
            )
            prev_mp3.unlink(missing_ok=True)

    if action in ("tts", "full_audio_pipeline", "align_whisper", "detect_beats_and_drops"):
        # Snapshot newly produced artifacts, reload projects_vol to pick up concurrent sibling jobs
        # (e.g. parallel full_audio_pipeline + detect_beats_and_drops), restore our freshly written files,
        # and compile a conflict-free merged scenes_src/_cues.ts.
        saved_local: dict[Path, bytes] = {}
        if action in ("tts", "full_audio_pipeline", "align_whisper"):
            for fp in (voice_raw, voice_enh, ts_json, audio_dir / "segments_meta.json"):
                if fp.exists():
                    saved_local[fp] = fp.read_bytes()
        elif action == "detect_beats_and_drops":
            if beats_json.exists():
                saved_local[beats_json] = beats_json.read_bytes()
        for fp, raw_b in saved_local.items():
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(raw_b)

        if ts_json.exists() or beats_json.exists():
            try:
                cues_info = mastering.compile_audio_cues_ts(pdir, segments_meta=segments_meta)
                result["cues_file"] = cues_info["cues_file"]
                result["timeline_master_file"] = cues_info.get("timeline_master_file", "timeline_master.md")
                result["cues_summary"] = cues_info
                if cues_info.get("timing_warnings"):
                    result["timing_warnings"] = cues_info["timing_warnings"]
            except Exception as exc:
                result["cues_error"] = str(exc)
            if (pdir / "choreography.json").exists():
                try:
                    result["compiled_score"] = choreography.compile_choreography(pdir)
                except Exception as exc:
                    result["compiled_score_error"] = str(exc)[:220]

    resp: dict[str, Any] = {
        "ok": True,
        "status": "done",
        "summary": f"Completed audio action `{action}` for `{project_id}`.",
        "estimated_cost_usd": estimate_cost_usd(1.0, 1.5, time.monotonic() - t0),
        "worker_duration_s": round(time.monotonic() - t0, 2),
        "next_step_hint": "Call timeline_otio(action='build') or inspect best_start_s before assemble_and_master.",
        "data": result,
    }
    if media_out:
        resp["media"] = media_out
    return resp


def _probe_video_file(path: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on downloaded video: {proc.stderr[:180]}")
    info = json.loads(proc.stdout or "{}")
    streams = info.get("streams") or []
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not v_stream:
        raise RuntimeError("Downloaded file contains no valid video stream.")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    return {
        "width": int(v_stream.get("width") or 0),
        "height": int(v_stream.get("height") or 0),
        "codec": str(v_stream.get("codec_name") or ""),
        "has_audio": has_audio,
        "duration_s": round(float((info.get("format") or {}).get("duration") or 0.0), 3),
    }


def _parse_ass_intervals(ass_path: Path) -> list[tuple[float, float]]:
    import re

    if not ass_path.exists():
        return []
    pat = re.compile(r"^Dialogue:\s*\d+,(\d+):(\d+):(\d+(?:\.\d+)?),(\d+):(\d+):(\d+(?:\.\d+)?),")
    spans: list[tuple[float, float]] = []
    for line in ass_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        m = pat.match(line)
        if not m:
            continue
        t0 = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        t1 = int(m.group(4)) * 3600 + int(m.group(5)) * 60 + float(m.group(6))
        if t1 > t0:
            spans.append((t0, t1))
    return spans


def _run_ytdlp_section(url: str, dest: Path, sec_start: float | None, sec_end: float | None) -> Path:
    import os
    import tempfile

    import yt_dlp

    s0 = max(0.0, float(sec_start or 0.0))
    s1 = float(sec_end) if sec_end is not None else (s0 + 15.0)
    if s1 <= s0 or (s1 - s0) > 180.0:
        raise ValueError("section_end_s - section_start_s must be in (0, 180] seconds.")
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "format": "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best",
        "merge_output_format": "mp4",
        "outtmpl": str(dest.with_suffix(".%(ext)s")),
        "download_ranges": lambda _info, _ydl: [{"start_time": s0, "end_time": s1}],
        "force_keyframes_at_cuts": True,
    }
    cookie_path: Path | None = None
    cookies_b64 = os.environ.get("YT_COOKIES_B64", "").strip()
    try:
        if cookies_b64:
            fd, raw_path = tempfile.mkstemp(prefix="oneall_yt_", suffix=".txt")
            os.close(fd)
            cookie_path = Path(raw_path)
            os.chmod(cookie_path, 0o600)
            cookie_path.write_bytes(base64.b64decode(cookies_b64))
            opts["cookiefile"] = str(cookie_path)
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
    except Exception as exc:
        raise RuntimeError(
            f"Public section ingest failed (site may block bots or require login; never bypass CAPTCHA): {str(exc)[:180]}"
        ) from exc
    finally:
        if cookie_path is not None:
            cookie_path.unlink(missing_ok=True)
    if not dest.exists():
        matches = sorted(dest.parent.glob(f"{dest.stem}.*"))
        if not matches:
            raise RuntimeError("yt-dlp did not produce an output clip.")
        return matches[0]
    return dest


def _resolve_sfx_path(raw_path: str, pdir: Path, brain_root: Path | None = None) -> Path | None:
    """Resolve library:, library/sfx/, project-relative, and mounted volume SFX paths safely."""
    raw = str(raw_path or "").strip()
    if not raw:
        return None
    b_root = brain_root or Path(BRAIN_MOUNT)
    if raw.startswith("library:"):
        fname = raw.split(":", 1)[1].lstrip("/\\")
        cand = workspace.safe_resolve(b_root / "library" / "sfx", fname)
        return cand if cand.exists() else None
    if raw.startswith("library/"):
        cand = workspace.safe_resolve(b_root, raw)
        return cand if cand.exists() else None
    p = Path(raw)
    if p.is_absolute():
        return p if p.exists() else None
    cand = workspace.safe_resolve(pdir, raw)
    return cand if cand.exists() else None


def _ingest_polyhaven_bundle(pdir: Path, data_ref: str, preferred_name: str) -> dict[str, Any]:
    import re as _re
    from urllib.parse import urlparse

    import httpx

    ph_id = ""
    if data_ref.startswith("polyhaven:"):
        ph_id = data_ref.split(":", 1)[1].strip()
    elif "api.polyhaven.com/files/" in data_ref:
        ph_id = data_ref.rstrip("/").split("/")[-1].strip()
    elif "dl.polyhaven.org" in data_ref or "dl.polyhaven.com" in data_ref:
        m_ph = _re.search(r"/gltf/(?:\d+k/)?([^/]+)/", data_ref)
        if m_ph:
            ph_id = m_ph.group(1)
    ph_id = _re.sub(r"[^a-zA-Z0-9_-]", "", ph_id)
    if not ph_id:
        raise RuntimeError(f"Could not extract Poly Haven asset ID from '{data_ref}'.")

    slug = _re.sub(r"[^a-zA-Z0-9_-]", "_", Path(preferred_name).stem or ph_id)[:48] or ph_id
    model_dir = workspace.safe_resolve(pdir / "assets" / "models", slug)
    model_dir.mkdir(parents=True, exist_ok=True)
    with httpx.Client(
        follow_redirects=True,
        timeout=60.0,
        headers={"User-Agent": provider_router.WIKIMEDIA_USER_AGENT},
    ) as client:
        fr = client.get(f"https://api.polyhaven.com/files/{ph_id}")
        fr.raise_for_status()
        bundle = provider_router._extract_polyhaven_gltf_bundle(fr.json())
        if not bundle:
            raise RuntimeError(f"Poly Haven asset '{ph_id}' has no downloadable glTF package.")
        main_url = str(bundle["url"])
        main_name = Path(urlparse(main_url).path).name or f"{slug}.gltf"
        main_dest = workspace.safe_resolve(model_dir, main_name)
        mr = client.get(main_url)
        mr.raise_for_status()
        main_dest.write_bytes(mr.content)
        total_bytes = len(mr.content)
        count_files = 1
        for rel_k, inc_url in (bundle.get("include") or {}).items():
            clean_rel = str(rel_k).lstrip("/\\")
            if not clean_rel or ".." in Path(clean_rel).parts:
                continue
            inc_dest = workspace.safe_resolve(model_dir, clean_rel)
            inc_dest.parent.mkdir(parents=True, exist_ok=True)
            ir = client.get(str(inc_url))
            ir.raise_for_status()
            inc_dest.write_bytes(ir.content)
            total_bytes += len(ir.content)
            count_files += 1
    rel_p = main_dest.relative_to(pdir).as_posix()
    static_p = main_dest.relative_to(pdir / "assets").as_posix()
    return {
        "ok": True,
        "path": str(main_dest),
        "rel_path": rel_p,
        "static_file_path": static_p,
        "size_bytes": total_bytes,
        "bundled_files_count": count_files,
        "format": "gltf_bundle",
        "preprocess": "none",
        "preprocess_detail": None,
    }


def _sanitize_and_inspect_svg(svg_text: str) -> tuple[str, dict[str, Any]]:
    """Strip unsafe scripts/handlers from SVG markup and extract viewBox/path_count/group_ids."""
    import re as _re
    import xml.etree.ElementTree as ET

    cleaned = _re.sub(r"<script\b[^>]*>.*?</script>", "", svg_text, flags=_re.IGNORECASE | _re.DOTALL)
    cleaned = _re.sub(r"<foreignObject\b[^>]*>.*?</foreignObject>", "", cleaned, flags=_re.IGNORECASE | _re.DOTALL)
    cleaned = _re.sub(r"\s+on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", cleaned, flags=_re.IGNORECASE)
    cleaned = _re.sub(r"\s+(?:xlink:)?href\s*=\s*(\"|')\s*javascript:[^\"']*\1", "", cleaned, flags=_re.IGNORECASE)

    meta: dict[str, Any] = {"viewBox": None, "width": None, "height": None, "path_count": 0, "group_ids": []}
    try:
        root = ET.fromstring(cleaned.encode("utf-8"))
        meta["viewBox"] = root.attrib.get("viewBox")
        meta["width"] = root.attrib.get("width")
        meta["height"] = root.attrib.get("height")
        prim_tags = {"path", "line", "polyline", "polygon", "circle", "rect", "ellipse"}
        path_count = 0
        group_ids: list[str] = []
        seen_ids: set[str] = set()
        for el in root.iter():
            tag = el.tag.split("}")[-1].lower() if "}" in el.tag else el.tag.lower()
            if tag in prim_tags:
                path_count += 1
            if tag == "g":
                gid = el.attrib.get("id")
                if gid and gid not in seen_ids and len(group_ids) < 24:
                    seen_ids.add(gid)
                    group_ids.append(gid)
        meta["path_count"] = path_count
        meta["group_ids"] = group_ids
    except Exception:
        pass
    return cleaned, meta


def _ingest_single_asset(
    pdir: Path,
    item: dict[str, Any],
    cache_dir: Path,
    manifest_lock: threading.Lock | None = None,
) -> dict[str, Any]:
    from urllib.parse import urlparse

    source_type = str(item.get("source_type", "url"))
    asset_kind = str(item.get("asset_kind", "image")).lower()
    save_char = bool(item.get("save_to_character_bank", False))
    dest_dir = pdir / ("character_bank" if save_char else "assets")
    filename = Path(str(item.get("filename") or "asset.bin")).name
    if not save_char and (asset_kind == "svg" or Path(filename).suffix.lower() == ".svg"):
        dest_dir = dest_dir / "vectors"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = workspace.safe_resolve(dest_dir, filename)
    data = str(item.get("data") or "")
    sec_start = item.get("section_start_s")
    sec_end = item.get("section_end_s")
    has_section = sec_start is not None or sec_end is not None

    if source_type == "url" and (
        data.startswith("polyhaven:")
        or "api.polyhaven.com/files/" in data
        or (
            ("dl.polyhaven.org" in data or "dl.polyhaven.com" in data)
            and urlparse(data).path.lower().endswith(".gltf")
        )
    ):
        ph_res = _ingest_polyhaven_bundle(pdir, data, filename)
        try:
            ph_entry = asset_passport.inspect_asset_passport(
                Path(ph_res["path"]), pdir, asset_kind="model_3d"
            )
            if manifest_lock is not None:
                with manifest_lock:
                    asset_passport.update_asset_manifest_and_ts(pdir, ph_entry)
            else:
                asset_passport.update_asset_manifest_and_ts(pdir, ph_entry)
            ph_res["passport"] = ph_entry
        except Exception:
            pass
        return ph_res

    if source_type == "base64":
        raw = data.split(",", 1)[1] if "," in data else data
        dest.write_bytes(base64.b64decode(raw))
    elif source_type == "r2_upload_key":
        download_file(data, dest)
    elif source_type == "url":
        data = net_safety.validate_public_http_url(data)
        parsed_path = urlparse(data).path.lower()
        is_hls = ".m3u8" in data.lower()
        is_direct_vid = parsed_path.endswith((".mp4", ".webm", ".mov", ".m4v"))
        if is_hls:
            s0 = max(0.0, float(sec_start or 0.0))
            dur = min(180.0, max(0.5, (float(sec_end) - s0) if sec_end is not None else 15.0))
            dest = dest.with_suffix(".mp4")
            cmd = ["ffmpeg", "-y"]
            if s0 > 0:
                cmd += ["-ss", f"{s0:.3f}"]
            cmd += [
                "-i", data, "-t", f"{dur:.3f}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "aac", "-movflags", "+faststart", str(dest),
            ]
            subprocess.run(cmd, capture_output=True, check=True, timeout=180)
        elif is_direct_vid and has_section:
            # Fast HTTP Range trim via FFmpeg (downloads only the requested segment).
            s0 = max(0.0, float(sec_start or 0.0))
            s1 = float(sec_end) if sec_end is not None else (s0 + 15.0)
            if s1 <= s0 or (s1 - s0) > 180.0:
                raise ValueError("section_end_s - section_start_s must be in (0, 180] seconds.")
            dest = dest.with_suffix(".mp4")
            cmd = [
                "ffmpeg", "-y", "-ss", f"{s0:.3f}", "-i", data, "-t", f"{(s1 - s0):.3f}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "aac", "-movflags", "+faststart", str(dest),
            ]
            subprocess.run(cmd, capture_output=True, check=True, timeout=180)
        elif has_section:
            dest = _run_ytdlp_section(data, dest, sec_start, sec_end)
        else:
            import httpx

            with httpx.Client(
                follow_redirects=True,
                timeout=60.0,
                headers={"User-Agent": provider_router.WIKIMEDIA_USER_AGENT},
            ) as client:
                with client.stream("GET", data) as r:
                    r.raise_for_status()
                    net_safety.validate_public_http_url(str(r.url))
                    ctype = (r.headers.get("content-type") or "").lower()
                    if "text/html" in ctype and asset_kind in ("video", "image", "audio", "model_3d"):
                        if asset_kind == "video":
                            dest = _run_ytdlp_section(str(r.url), dest, 0.0, 15.0)
                        else:
                            raise RuntimeError(f"URL returned text/html instead of {asset_kind}; pick a direct media URL.")
                    else:
                        total_read = 0
                        with dest.open("wb") as fh:
                            for chunk in r.iter_bytes(chunk_size=65536):
                                if chunk:
                                    total_read += len(chunk)
                                    if total_read > net_safety.MAX_INGEST_DOWNLOAD_BYTES:
                                        raise RuntimeError(
                                            f"Remote download exceeded {net_safety.MAX_INGEST_DOWNLOAD_BYTES // (1024 * 1024)} MiB safety cap."
                                        )
                                    fh.write(chunk)
    else:
        raise ValueError(
            f"Unsupported source_type: `{source_type}`. Valid: base64, url, r2_upload_key, request_upload_url."
        )

    video_probe: dict[str, Any] | None = None
    if asset_kind == "video" or dest.suffix.lower() in (".mp4", ".webm", ".mov", ".m4v"):
        video_probe = _probe_video_file(dest)

    preprocess = str(item.get("preprocess", "none"))
    preprocess_res: dict[str, Any] | None = None
    if preprocess == "remove_bg_birefnet":
        out_path = dest.with_name(f"{dest.stem}_nobg.png")
        preprocess_res = vision_edit.remove_bg_birefnet(dest, out_path, cache_dir / "rembg")
        dest = out_path
    elif preprocess == "depth_map_3d":
        out_path = dest.with_name(f"{dest.stem}_depth.png")
        preprocess_res = vision_edit.depth_map_3d(dest, out_path, cache_dir / "depth")
        dest = out_path
    elif preprocess == "vectorize_svg":
        out_path = dest.with_suffix(".svg")
        preprocess_res = vision_edit.vectorize_svg(dest, out_path)
        dest = out_path
    elif preprocess == "auto_reframe_9x16":
        out_path = dest.with_name(f"{dest.stem}_9x16.mp4")
        preprocess_res = vision_edit.auto_reframe_9x16(dest, out_path)
        dest = out_path
    elif preprocess == "denoise_deepfilternet":
        out_path = dest.with_name(f"{dest.stem}_denoised.wav")
        preprocess_res = vision_edit.denoise_deepfilternet(dest, out_path)
        dest = out_path

    svg_meta: dict[str, Any] | None = None
    if not save_char and (asset_kind == "svg" or dest.suffix.lower() == ".svg"):
        sanitized, svg_meta = _sanitize_and_inspect_svg(dest.read_text(encoding="utf-8", errors="replace"))
        dest.write_text(sanitized, encoding="utf-8")

    out_obj: dict[str, Any] = {
        "ok": True,
        "path": str(dest),
        "rel_path": dest.relative_to(pdir).as_posix(),
        "size_bytes": dest.stat().st_size,
        "preprocess": preprocess,
        "preprocess_detail": preprocess_res,
    }
    if not save_char and (asset_kind in ("model_3d", "svg") or dest.suffix.lower() in (".glb", ".gltf", ".svg")):
        out_obj["static_file_path"] = dest.relative_to(pdir / "assets").as_posix()
    if svg_meta is not None:
        out_obj["svg_meta"] = svg_meta
    if video_probe is not None:
        out_obj["video_probe"] = video_probe
    try:
        raw_note = str(item.get("note") or "").strip()[:400] or None
        p_entry = asset_passport.inspect_asset_passport(
            dest, pdir, asset_kind=asset_kind, video_probe=video_probe, svg_meta=svg_meta, note=raw_note
        )
        if manifest_lock is not None:
            with manifest_lock:
                asset_passport.update_asset_manifest_and_ts(pdir, p_entry)
        else:
            asset_passport.update_asset_manifest_and_ts(pdir, p_entry)
        out_obj["passport"] = p_entry
    except Exception:
        pass
    return out_obj


def media_ingest_asset(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    from concurrent.futures import ThreadPoolExecutor

    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    cache_dir = Path(BRAIN_MOUNT) / "cache" / "vision"

    batch = args.get("items")
    if isinstance(batch, list) and batch:
        if len(batch) > 8:
            return {
                "ok": False,
                "status": "failed",
                "error_code": "TOO_MANY_ITEMS",
                "summary": f"Batch ingest supports <= 8 items per call (received {len(batch)}).",
                "next_step_hint": "Split items into batches of <= 8.",
            }
        results: list[dict[str, Any]] = []
        manifest_lock = threading.Lock()
        with ThreadPoolExecutor(max_workers=min(4, len(batch))) as pool:
            futs = [pool.submit(_ingest_single_asset, pdir, it, cache_dir, manifest_lock) for it in batch]
            for idx, fut in enumerate(futs):
                try:
                    results.append(fut.result())
                except Exception as exc:
                    results.append({"ok": False, "index": idx, "error": str(exc)[:240]})
        ok_count = sum(1 for r in results if r.get("ok"))
        return {
            "ok": ok_count > 0,
            "status": "done" if ok_count == len(results) else "failed",
            "summary": f"Batch ingested {ok_count}/{len(results)} asset(s) + updated scenes_src/_assets.ts.",
            "estimated_cost_usd": estimate_cost_usd(1.0, 2.0, time.monotonic() - t0),
            "next_step_hint": "Import ./_assets in TSX for subject_bbox, zone_luminance, best_text_zone; call inspect_video on clips.",
            "data": {"items": results, "ok_count": ok_count},
        }

    try:
        res = _ingest_single_asset(pdir, args, cache_dir)
    except Exception as exc:
        return {
            "ok": False,
            "status": "failed",
            "error_code": "INGEST_FAILED",
            "summary": str(exc)[:260],
            "next_step_hint": "Check source URL/key or fall back to another Tier-1 source from find_real_media.",
        }
    return {
        "ok": True,
        "status": "done",
        "summary": f"Ingested `{Path(res['path']).name}` ({res['size_bytes']} bytes, preprocess={res['preprocess']}).",
        "estimated_cost_usd": estimate_cost_usd(1.0, 2.0, time.monotonic() - t0),
        "data": res,
    }


def media_fetch_media(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    res = _to_plain_json(provider_router.fetch_media(Path(BRAIN_MOUNT), pdir, args))
    res["status"] = "done" if res.get("ok") else "failed"
    res["estimated_cost_usd"] = estimate_cost_usd(0.25, 0.25, time.monotonic() - t0)
    return res


def media_assemble_and_master(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    scenes_cache = pdir / "scenes_cache"
    sb_file = pdir / "storyboard.json"
    sb = json.loads(sb_file.read_text(encoding="utf-8")) if sb_file.exists() else {}
    clip_entries = mastering.order_scene_clips(scenes_cache, sb)
    if not clip_entries:
        return {
            "ok": False,
            "status": "failed",
            "error_code": "NO_SCENES",
            "summary": "No rendered scene clips found in scenes_cache/.",
            "next_step_hint": "Call render_scenes(project_id=..., scene_ids='all') before assemble_and_master.",
        }

    from modal_studio.config import (
        ALLOWED_FPS,
        DELIVERY_PROFILES,
        infer_default_profile_and_safe_zone,
    )

    profile, safe_zone = infer_default_profile_and_safe_zone(
        sb, delivery_profile=args.get("delivery_profile"), safe_zone=args.get("safe_zone")
    )

    prof_cfg = DELIVERY_PROFILES.get(profile, DELIVERY_PROFILES["social_9x16"])
    req_fps = args.get("fps") or sb.get("fps")
    fps_val = int(req_fps) if req_fps in ALLOWED_FPS else int(prof_cfg["fps"])

    voice_enh = pdir / "audio" / "voice_enhanced.wav"
    narration_wav = pdir / "audio" / "narration.wav"
    voice_raw = pdir / "audio" / "voice_raw.wav"
    premixed_wav = pdir / "audio" / "master_mix.wav"
    can_reuse_premixed, premixed_check_reason = _should_reuse_premixed_wav(pdir, premixed_wav, args)
    use_premixed_wav: Path | None = premixed_wav if can_reuse_premixed else None
    # Never create a 2s _silence.wav for music-only videos!
    audio_in: Path | None = (
        voice_enh
        if voice_enh.exists()
        else (
            narration_wav
            if narration_wav.exists()
            else (voice_raw if voice_raw.exists() else None)
        )
    )
    target_audio_dur = (
        mastering._probe_video_duration(use_premixed_wav)
        if use_premixed_wav is not None
        else (mastering._probe_video_duration(audio_in) if audio_in is not None else None)
    )
    auto_pad_xfade = bool(args.get("auto_pad_xfade", True))

    raw_video = pdir / "_raw_concat.mp4"
    concat_info = mastering.concat_clips_with_transitions(
        clip_entries,
        raw_video,
        fps=fps_val,
        width=int(prof_cfg["width"]),
        height=int(prof_cfg["height"]),
        auto_pad_xfade=auto_pad_xfade,
        target_audio_dur=target_audio_dur,
    )

    # Load optional compiled mix cues generated by Unified Cue-Graph Compiler (choreography.json)
    compiled_cues: dict[str, Any] = {}
    compiled_cues_file = pdir / "audio" / "compiled_mix_cues.json"
    if compiled_cues_file.exists():
        try:
            loaded_cc = json.loads(compiled_cues_file.read_text(encoding="utf-8"))
            if isinstance(loaded_cc, dict):
                compiled_cues = loaded_cc
        except Exception:
            compiled_cues = {}
    compiled_thumb_time_s = compiled_cues.get("thumbnail_time_s")

    # Optional 4-layer audio sources (music, SFX events, room tone, real clip_audio)
    music_candidate = pdir / "audio" / "music.mp3"
    if not music_candidate.exists():
        music_candidate = pdir / "audio" / "music.wav"
    music_path = music_candidate if music_candidate.exists() else None
    sfx_events: list[dict[str, Any]] = []
    raw_sfx_list: list[Any] = []
    inline_sfx = args.get("sfx_events")
    sfx_manifest = pdir / "audio" / "sfx_events.json"
    if isinstance(inline_sfx, list):
        raw_sfx_list = inline_sfx
    elif sfx_manifest.exists():
        try:
            loaded = json.loads(sfx_manifest.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                raw_sfx_list = loaded
        except Exception:
            raw_sfx_list = []
    elif isinstance(compiled_cues.get("sfx_events"), list):
        raw_sfx_list = compiled_cues["sfx_events"]

    if raw_sfx_list:
        import re as _re

        synth_dir = pdir / "audio" / "_synth_sfx"
        for idx_sfx, ev in enumerate(raw_sfx_list):
            if not isinstance(ev, dict):
                continue
            synth_kind = str(ev.get("synth") or "").strip().lower()
            if synth_kind and not ev.get("path"):
                resolved_sk, _matched_sk = mastering.resolve_synth_sfx_kind(synth_kind)
                safe_k = _re.sub(r"[^a-z0-9_-]", "_", resolved_sk)[:24] or "sfx"
                out_wav = synth_dir / f"cue_{idx_sfx:02d}_{safe_k}.wav"
                try:
                    mastering.synth_sfx(
                        resolved_sk,
                        out_wav,
                        duration_s=float(ev["duration_s"]) if ev.get("duration_s") is not None else None,
                        pitch_scale=float(ev.get("pitch_scale", 1.0) or 1.0),
                        brightness=float(ev["brightness"]) if ev.get("brightness") is not None else 0.5,
                        seed=int(ev["seed"]) if ev.get("seed") is not None else (idx_sfx + 17),
                        reverb=float(ev["reverb"]) if ev.get("reverb") is not None else 0.15,
                    )
                    cue_ev = {**ev, "path": str(out_wav)}
                    if cue_ev.get("gain_db") is None and cue_ev.get("volume") is None:
                        cue_ev["gain_db"] = -18.0
                    sfx_events.append(cue_ev)
                except Exception:
                    continue
            elif ev.get("path"):
                try:
                    resolved = _resolve_sfx_path(str(ev["path"]), pdir)
                except ValueError:
                    resolved = None
                if resolved is not None:
                    sfx_events.append({**ev, "path": str(resolved)})
    music_segments: list[dict[str, Any]] = []
    raw_msegs = args.get("music_segments")
    if raw_msegs is None and isinstance(compiled_cues.get("music_segments"), list):
        raw_msegs = compiled_cues["music_segments"]
    if isinstance(raw_msegs, list):
        for seg in raw_msegs:
            if not isinstance(seg, dict) or not seg.get("path"):
                continue
            try:
                resolved_m = _resolve_sfx_path(str(seg["path"]), pdir)
            except ValueError:
                resolved_m = None
            if resolved_m is not None:
                music_segments.append({**seg, "path": str(resolved_m)})
    room_tone_path = pdir / "audio" / "room_tone.wav"
    if not room_tone_path.exists():
        room_tone_path = None

    # Gather real clip original audio tracks (single dict, multi-cue clip_audio[], or top-level clip_audio_events[])
    from modal_studio.workers.studio_visual import (
        _extract_single_clip_audio,
        _normalize_clip_audio_entries,
    )

    clip_audio_tracks: list[dict[str, Any]] = []
    timeline_map = {t["id"]: t for t in (concat_info.get("scene_timeline") or [])}
    for idx, sc in enumerate(sb.get("scenes") or [], start=1):
        if not isinstance(sc, dict):
            continue
        sid = str(sc.get("id", f"scene_{idx:02d}"))
        raw_ca = (sc.get("audio") or {}).get("clip_audio")
        if raw_ca is None:
            raw_ca = sc.get("clip_audio")
        is_list = isinstance(raw_ca, list)
        entries = _normalize_clip_audio_entries(sc)
        if not entries:
            continue
        tl = timeline_map.get(sid) or {}
        base_start = float(tl.get("start_s", 0.0))
        scene_dur = float(tl.get("duration_s", sc.get("duration_s", 3.0)) or 3.0)
        vis = sc.get("visual") or {}
        for k, ca in enumerate(entries):
            mode = str(ca.get("mode") or "ambient").lower()
            wav_path = pdir / "audio" / (f"clip_{sid}_{k:02d}.wav" if is_list else f"clip_{sid}.wav")
            if not wav_path.exists():
                built = _extract_single_clip_audio(pdir, ca, vis, scene_dur, wav_path)
                if built is None:
                    continue
            rel_offset = float(ca.get("timeline_start_s", 0.0) or 0.0)
            clip_audio_tracks.append(
                {
                    "scene_id": f"{sid}_{k:02d}" if is_list else sid,
                    "path": str(wav_path),
                    "mode": mode,
                    "start_s": base_start + max(0.0, rel_offset),
                    "volume": float(ca.get("volume", 1.0 if mode == "soundbite" else 0.2)),
                    "j_cut_s": float(ca.get("j_cut_s", 0.0) or 0.0),
                    "l_cut_s": float(ca.get("l_cut_s", 0.0) or 0.0),
                }
            )

    top_clip_events = list(sb.get("clip_audio_events")) if isinstance(sb.get("clip_audio_events"), list) else []
    seen_clip_keys = {
        (str(e.get("asset_path") or ""), round(float(e.get("timeline_start_s", 0.0) or 0.0), 2))
        for e in top_clip_events
        if isinstance(e, dict)
    }
    for ce in (compiled_cues.get("clip_audio_events") or []):
        if not isinstance(ce, dict):
            continue
        ck = (str(ce.get("asset_path") or ""), round(float(ce.get("timeline_start_s", 0.0) or 0.0), 2))
        if ck not in seen_clip_keys:
            seen_clip_keys.add(ck)
            top_clip_events.append(ce)
    for k, ca in enumerate(top_clip_events):
        if not isinstance(ca, dict):
            continue
        mode = str(ca.get("mode") or "ambient").lower()
        if mode not in ("ambient", "soundbite"):
            continue
        wav_path = pdir / "audio" / f"clip_ev_{k:02d}.wav"
        if not wav_path.exists():
            built = _extract_single_clip_audio(pdir, ca, {}, float(ca.get("duration_s", 3.0) or 3.0), wav_path)
            if built is None:
                continue
        clip_audio_tracks.append(
            {
                "scene_id": f"ev_{k:02d}",
                "path": str(wav_path),
                "mode": mode,
                "start_s": max(0.0, float(ca.get("timeline_start_s", 0.0) or 0.0)),
                "volume": float(ca.get("volume", 1.0 if mode == "soundbite" else 0.2)),
                "j_cut_s": float(ca.get("j_cut_s", 0.0) or 0.0),
                "l_cut_s": float(ca.get("l_cut_s", 0.0) or 0.0),
            }
        )

    # Optional .cube LUT (40-60% strength blend)
    lut_name = str(args.get("lut_name") or "").strip()
    lut_path: Path | None = None
    if lut_name:
        for base in (pdir / "assets", Path(BRAIN_MOUNT) / "library" / "luts"):
            cand = base / Path(lut_name).name
            if cand.exists():
                lut_path = cand
                break

    words: list[dict[str, Any]] | None = None
    ts_json = pdir / "audio" / "word_timestamps.json"
    custom_captions = args.get("custom_captions") if isinstance(args.get("custom_captions"), list) else None
    raw_burn = args.get("burn_captions")
    auto_skipped_ass = False
    if raw_burn is None:
        if not custom_captions and _detect_native_synced_captions(pdir):
            burn_captions_flag = False
            auto_skipped_ass = True
        else:
            burn_captions_flag = True
    else:
        burn_captions_flag = bool(raw_burn)
    if burn_captions_flag and ts_json.exists():
        try:
            words = json.loads(ts_json.read_text(encoding="utf-8")).get("words") or None
        except Exception:
            words = None

    caption_style = str(args.get("caption_style") or sb.get("caption_style") or "word_highlight")
    music_balance_mode = str(args.get("music_balance_mode") or sb.get("music_balance_mode") or "underscore")
    music_target_gap_db = args.get("music_target_gap_db")
    video_dur = mastering._probe_video_duration(raw_video)

    master_info = mastering.master_video_with_profile(
        video_in=raw_video,
        audio_in=audio_in,
        final_mp4=pdir / "final.mp4",
        preview_mp4=pdir / "preview.mp4",
        delivery_profile=profile,
        anti_banding_grain=bool(args.get("anti_banding_grain", False)),
        target_lufs=args.get("target_lufs"),
        music_path=music_path,
        sfx_events=sfx_events,
        room_tone_path=room_tone_path,
        lut_path=lut_path,
        lut_strength=float(args.get("lut_strength", 0.5)),
        burn_captions=burn_captions_flag,
        words=words,
        safe_zone=safe_zone,
        fonts_dir=Path(BRAIN_MOUNT) / "library" / "fonts",
        caption_style=caption_style,
        custom_captions=custom_captions,
        fps_override=fps_val,
        music_start_s=float(args.get("music_start_s", 0.0) or 0.0),
        music_fade_out_s=float(args.get("music_fade_out_s", 1.5) if args.get("music_fade_out_s") is not None else 1.5),
        seamless_loop=bool(args.get("seamless_loop", False)),
        clip_audio_tracks=clip_audio_tracks,
        target_duration_s=video_dur,
        music_segments=music_segments or None,
        music_balance_mode=music_balance_mode,
        music_target_gap_db=float(music_target_gap_db) if music_target_gap_db is not None else None,
        silence_windows=(
            args.get("silence_windows")
            if isinstance(args.get("silence_windows"), list)
            else (
                compiled_cues.get("silence_windows")
                if isinstance(compiled_cues.get("silence_windows"), list)
                else None
            )
        ),
        premixed_audio_wav=use_premixed_wav,
        skip_preview=True,
    )
    transition_times = [
        float(t["end_s"])
        for t in (concat_info.get("scene_timeline") or [])[:-1]
        if isinstance(t, dict) and t.get("end_s") is not None
    ]
    (pdir / "qc_reports").mkdir(exist_ok=True)
    (pdir / "qc_reports" / "timeline_cuts.json").write_text(
        json.dumps({"transition_times": transition_times}, indent=2), encoding="utf-8"
    )
    mix_telemetry = master_info.get("audio_mix") if isinstance(master_info.get("audio_mix"), dict) else None
    if args.get("target_lufs") is not None:
        if mix_telemetry is None:
            mix_telemetry = {}
        mix_telemetry["target_lufs"] = float(args["target_lufs"])
    if mix_telemetry:
        (pdir / "qc_reports" / "mix_telemetry.json").write_text(
            json.dumps(mix_telemetry, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    master_info["concat"] = concat_info
    master_info["clip_audio_count"] = len(clip_audio_tracks)
    master_info["music_segments_count"] = len(music_segments)
    master_info["compiled_mix_cues_used"] = bool(compiled_cues)
    master_info["premixed_reused"] = bool(
        master_info.get("premixed_reused")
        or (master_info.get("pass1_stats") or {}).get("premixed_reused")
    )
    master_info["premixed_check"] = premixed_check_reason
    if auto_skipped_ass:
        master_info["auto_skipped_ass_native_captions"] = True

    # Extract caption-free thumbnail_clean.jpg AND encode preview.mp4 in parallel BEFORE deleting raw_video!
    import concurrent.futures as _cf

    clean_thumb_out = pdir / "thumbnail_clean.jpg"
    req_thumb_t = args.get("thumbnail_time_s")
    resolved_thumb_t = req_thumb_t if req_thumb_t is not None else compiled_thumb_time_s

    def _run_thumb() -> None:
        try:
            vision_edit.extract_best_thumbnail(
                raw_video,
                clean_thumb_out,
                time_s=float(resolved_thumb_t) if resolved_thumb_t is not None else None,
                avoid_times=transition_times or None,
            )
        except Exception:
            pass

    def _run_preview() -> None:
        mastering.generate_preview_mp4(pdir / "final.mp4", pdir / "preview.mp4")

    with _cf.ThreadPoolExecutor(max_workers=2) as _pool:
        _f_prev = _pool.submit(_run_preview)
        _f_thumb = _pool.submit(_run_thumb)
        _f_prev.result()
        _f_thumb.result()

    master_info["clean_thumbnail_ready"] = clean_thumb_out.exists()
    raw_video.unlink(missing_ok=True)

    data: dict[str, Any] = {"master": master_info}
    media: list[dict[str, Any]] = []
    if args.get("auto_audit", True):
        final_file = pdir / "final.mp4"
        dt_file = pdir / "design_tokens.json"
        dt_obj = json.loads(dt_file.read_text(encoding="utf-8")) if dt_file.exists() else None
        audit = qc_gate.run_ffmpeg_audit(
            final_file,
            delivery_profile=profile,
            exceptions=sb.get("intentional_exceptions"),
            safe_zone=safe_zone,
            mix_telemetry=mix_telemetry,
            storyboard=sb,
            beats_json=pdir / "audio" / "beats.json",
            words_json=pdir / "audio" / "word_timestamps.json",
            design_tokens=dt_obj,
            target_lufs=float(args["target_lufs"]) if args.get("target_lufs") is not None else None,
        )
        stat_info = final_file.stat()
        audit_to_save = {
            **audit,
            "_source_fingerprint": {
                "v": 11,
                "size_bytes": stat_info.st_size,
                "mtime_ns": stat_info.st_mtime_ns,
                "delivery_profile": profile,
                "safe_zone": safe_zone,
            },
        }
        (pdir / "qc_reports").mkdir(exist_ok=True)
        (pdir / "qc_reports" / "audit.json").write_text(
            json.dumps(audit_to_save, indent=2), encoding="utf-8"
        )
        data["audit"] = audit

    return {
        "ok": True,
        "status": "done",
        "summary": f"Mastered final.mp4 ({profile}).",
        "estimated_cost_usd": estimate_cost_usd(1.5, 2.0, time.monotonic() - t0),
        "worker_duration_s": round(time.monotonic() - t0, 2),
        "next_step_hint": "Call qc_and_publish(action='audit') to inspect Contact Sheet & Audio Chart.",
        "data": data,
        "media": media,
    }


def media_qc_audit(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    final_mp4 = pdir / "final.mp4"
    if not final_mp4.exists():
        return {
            "ok": False,
            "status": "failed",
            "summary": "final.mp4 not found. Run assemble_and_master first.",
        }

    from modal_studio.config import infer_default_profile_and_safe_zone

    sb_file = pdir / "storyboard.json"
    sb = json.loads(sb_file.read_text(encoding="utf-8")) if sb_file.exists() else {}
    profile, safe_zone = infer_default_profile_and_safe_zone(
        sb, delivery_profile=args.get("delivery_profile"), safe_zone=args.get("safe_zone")
    )
    qc_dir = pdir / "qc_reports"
    qc_dir.mkdir(exist_ok=True)
    audit_file = qc_dir / "audit.json"
    stat_info = final_mp4.stat()
    expected_fp = {
        "v": 11,
        "size_bytes": stat_info.st_size,
        "mtime_ns": stat_info.st_mtime_ns,
        "delivery_profile": profile,
        "safe_zone": safe_zone,
    }
    audit: dict[str, Any] | None = None
    reused_audit = False
    if audit_file.exists() and not args.get("force"):
        try:
            cached = json.loads(audit_file.read_text(encoding="utf-8"))
            if cached.get("_source_fingerprint") == expected_fp:
                audit = {k: v for k, v in cached.items() if k != "_source_fingerprint"}
                reused_audit = True
        except Exception:
            audit = None
    if audit is None:
        dt_file = pdir / "design_tokens.json"
        dt_obj = json.loads(dt_file.read_text(encoding="utf-8")) if dt_file.exists() else None
        audit = qc_gate.run_ffmpeg_audit(
            final_mp4,
            delivery_profile=profile,
            exceptions=sb.get("intentional_exceptions"),
            safe_zone=safe_zone,
            storyboard=sb,
            beats_json=pdir / "audio" / "beats.json",
            words_json=pdir / "audio" / "word_timestamps.json",
            design_tokens=dt_obj,
        )
        audit_file.write_text(
            json.dumps({**audit, "_source_fingerprint": expected_fp}, indent=2), encoding="utf-8"
        )

    sheet_path, sheet_b64 = qc_gate.generate_contact_sheet(
        final_mp4, qc_dir / "contact_sheet.jpg", safe_zone=safe_zone
    )
    frame_xray_file = qc_dir / "contact_sheet_xray.json"
    if frame_xray_file.exists():
        try:
            fx_data = json.loads(frame_xray_file.read_text(encoding="utf-8"))
            if isinstance(fx_data, dict):
                xray_block = dict(audit.get("director_xray") or {})
                xray_block["frame_xray"] = fx_data
                audit["director_xray"] = xray_block
        except Exception:
            pass
    chart_path, chart_b64 = qc_gate.generate_audio_chart(
        final_mp4, qc_dir / "audio_chart.jpg", audit
    )

    media: list[dict[str, Any]] = [
        {"inline_base64": sheet_b64, "mime_type": "image/jpeg", "label": "contact_sheet"},
        {"inline_base64": chart_b64, "mime_type": "image/jpeg", "label": "audio_chart"},
    ]
    try:
        r2_sheet = f"outputs/{project_id}/qc/contact_sheet.jpg"
        r2_chart = f"outputs/{project_id}/qc/audio_chart.jpg"
        upload_file(r2_sheet, sheet_path, "image/jpeg")
        upload_file(r2_chart, chart_path, "image/jpeg")
        media[0]["r2_key"] = r2_sheet
        media[1]["r2_key"] = r2_chart
    except Exception:
        pass

    xray_info = audit.get("director_xray") if isinstance(audit.get("director_xray"), dict) else {}
    smooth_val = xray_info.get("motion_smoothness_score")
    spikes_val = xray_info.get("jitter_spikes")
    spike_ts = xray_info.get("spike_timestamps_s") or []
    spike_ts_note = (
        f" @ [{','.join(f'{t}s' for t in spike_ts[:6])}]"
        if isinstance(spike_ts, list) and spike_ts
        else ""
    )
    stag_spans = (audit.get("visual_stagnation") or {}).get("stagnant_spans") or []
    stag_note = f" | stagnant={len(stag_spans)}" if stag_spans else ""
    smooth_part = (
        f" | smoothness={smooth_val} (spikes={spikes_val if spikes_val is not None else 0}{spike_ts_note}){stag_note}"
        if smooth_val is not None
        else stag_note
    )
    return {
        "ok": True,
        "status": "done",
        "summary": (
            f"Audit passed={audit['passed']} | LUFS={audit['integrated_lufs']} | "
            f"TP={audit['true_peak_dbtp']}{smooth_part}{' (cached)' if reused_audit else ''}."
        ),
        "estimated_cost_usd": estimate_cost_usd(1.0, 1.5, time.monotonic() - t0),
        "worker_duration_s": round(time.monotonic() - t0, 2),
        "next_step_hint": "Inspect Contact Sheet & Audio Chart, then call qc_and_publish(action='publish').",
        "data": {**audit, "reused_cached_audit": reused_audit},
        "media": media,
    }


def media_qc_publish(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    final_mp4 = pdir / "final.mp4"
    if not final_mp4.exists():
        return {
            "ok": False,
            "status": "failed",
            "summary": "final.mp4 not found; run assemble_and_master first.",
        }
    audit_file = pdir / "qc_reports" / "audit.json"
    if not audit_file.exists():
        return {
            "ok": False,
            "status": "failed",
            "summary": "Run qc_and_publish(action='audit') first to verify container/codec integrity.",
        }
    audit = json.loads(audit_file.read_text(encoding="utf-8"))
    if not audit.get("delivery_spec_ok", True) or float(audit.get("duration_s", 0.0) or 0.0) <= 0:
        return {
            "ok": False,
            "status": "failed",
            "summary": "Container/codec integrity check failed; cannot publish a corrupted video.",
            "data": audit,
        }

    # v13.0: Never block publish for artistic/advisory metrics or force waive_audit_reason.
    waive_reason = str(args.get("waive_audit_reason") or "").strip()

    final_key = f"outputs/{project_id}/final.mp4"
    prev_key = f"outputs/{project_id}/preview.mp4"
    thumb_key = f"outputs/{project_id}/thumbnail.jpg"
    upload_file(final_key, final_mp4, "video/mp4")
    if (pdir / "preview.mp4").exists():
        upload_file(prev_key, pdir / "preview.mp4", "video/mp4")

    # Export crisp full-HD thumbnail.jpg alongside final.mp4 for Publish Kit
    thumb_out = pdir / "thumbnail.jpg"
    thumb_time_s = args.get("thumbnail_time_s")
    thumb_path_arg = str(args.get("thumbnail_path") or "").strip()
    custom_thumb: Path | None = None
    if thumb_path_arg:
        if Path(thumb_path_arg).is_absolute():
            return {
                "ok": False,
                "status": "failed",
                "error_code": "INVALID_PATH",
                "summary": "thumbnail_path must be a project-relative path inside the project workspace.",
            }
        custom_thumb = workspace.safe_resolve(pdir, thumb_path_arg)
    elif thumb_time_s is None and (pdir / "thumbnail_clean.jpg").exists():
        custom_thumb = pdir / "thumbnail_clean.jpg"
    has_thumb = False
    try:
        cap_intervals = _parse_ass_intervals(pdir / "_captions.ass")
        if not cap_intervals and (pdir / "audio" / "word_timestamps.json").exists():
            wt = json.loads((pdir / "audio" / "word_timestamps.json").read_text(encoding="utf-8"))
            cap_intervals = [
                (float(w["start"]), float(w["end"]))
                for w in (wt.get("words") or [])
                if "start" in w and "end" in w and float(w["end"]) > float(w["start"])
            ]
        avoid_times: list[float] = []
        cuts_file = pdir / "qc_reports" / "timeline_cuts.json"
        if cuts_file.exists():
            try:
                avoid_times = [
                    float(x) for x in (json.loads(cuts_file.read_text(encoding="utf-8")).get("transition_times") or [])
                ]
            except Exception:
                avoid_times = []
        vision_edit.extract_best_thumbnail(
            final_mp4,
            thumb_out,
            time_s=float(thumb_time_s) if thumb_time_s is not None else None,
            custom_path=custom_thumb,
            caption_intervals=cap_intervals or None,
            avoid_times=avoid_times or None,
        )
        upload_file(thumb_key, thumb_out, "image/jpeg")
        has_thumb = True
    except Exception:
        has_thumb = False

    extra_dna = args.get("creative_dna") if isinstance(args.get("creative_dna"), dict) else None
    dna = workspace.extract_project_dna(pdir, audit, extra_dna=extra_dna, audit_waiver=waive_reason)
    dna_recorded = workspace.record_published_dna(Path(PROJECTS_MOUNT), project_id, dna)
    status_label = "passed" if audit.get("passed") else "waived"
    data_out: dict[str, Any] = {
        "final_r2_key": final_key,
        "preview_r2_key": prev_key,
        "thumbnail_r2_key": thumb_key if has_thumb else None,
        "dna_recorded": dna_recorded,
        "audit_status": status_label,
    }
    if waive_reason:
        data_out["audit_waiver"] = waive_reason
    media_out: list[dict[str, Any]] = [{"r2_key": final_key, "mime_type": "video/mp4", "label": "final_mp4"}]
    if has_thumb:
        media_out.append({"r2_key": thumb_key, "mime_type": "image/jpeg", "label": "thumbnail_jpg"})
    return {
        "ok": True,
        "status": "done",
        "summary": f"Published `{project_id}` to R2 (audit={status_label}, thumbnail={has_thumb}).",
        "next_step_hint": "Deliver final.mp4 URL + thumbnail.jpg URL + platform Title / Caption / Hashtags.",
        "estimated_cost_usd": estimate_cost_usd(0.5, 0.5, time.monotonic() - t0),
        "data": data_out,
        "media": media_out,
    }


def media_exec_compute(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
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
        return {"ok": False, "status": "failed", "summary": "Provide `command` or `script`."}
    return {
        "ok": proc.returncode == 0,
        "status": "done" if proc.returncode == 0 else "failed",
        "summary": f"exec_compute exit={proc.returncode}",
        "estimated_cost_usd": estimate_cost_usd(1.0, 1.0, time.monotonic() - t0),
        "worker_duration_s": round(time.monotonic() - t0, 2),
        "data": {
            "returncode": proc.returncode,
            "stdout": proc.stdout[-1500:],
            "stderr": proc.stderr[-1500:],
        },
    }



def media_research_and_trends(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    action = str(args.get("action", "find_real_media"))
    url = str(args.get("url") or "").strip()
    urls_raw = args.get("urls")
    urls = [str(u).strip() for u in urls_raw if str(u).strip()][:4] if isinstance(urls_raw, list) else None
    query = str(args.get("query") or "").strip()
    lang = str(args.get("lang") or "vi")
    geo = str(args.get("geo") or ("VN" if lang.lower().startswith("vi") else "US"))
    category = str(args.get("category") or "all")
    mode = str(args.get("mode") or "news")
    media_type = str(args.get("media_type") or "image")
    max_results = int(args.get("max_results") or 8)
    size = str(args.get("size") or "Large")
    time_limit = args.get("time")
    orientation = str(args.get("orientation") or "any")

    work_dir = Path("/tmp/oneall_research")
    work_dir.mkdir(parents=True, exist_ok=True)
    media_out: list[dict[str, Any]] = []
    pdir: Path | None = None
    if project_id:
        pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
        pdir.mkdir(parents=True, exist_ok=True)

    try:
        if action == "web_research":
            data = vision_edit.research_web_research(
                query=query,
                mode=mode,
                lang=lang,
                geo=geo,
                category=category,
                max_results=max_results,
                time_limit=str(time_limit) if time_limit else None,
            )
        elif action == "find_real_media":
            out_dir = (pdir / "qc_reports") if pdir is not None else work_dir
            data, grid_path, grid_b64 = vision_edit.research_find_real_media(
                url=url,
                query=query,
                media_type=media_type,
                lang=lang,
                max_results=max_results,
                size=size,
                time_limit=str(time_limit) if time_limit else None,
                orientation=orientation,
                out_dir=out_dir,
                urls=urls,
                include_article_text=bool(args.get("include_article_text", False)),
            )
            if grid_path and grid_b64:
                entry: dict[str, Any] = {
                    "inline_base64": grid_b64,
                    "mime_type": "image/jpeg",
                    "label": "candidates_grid",
                }
                if project_id:
                    try:
                        r2_key = f"outputs/{project_id}/qc/candidates_grid.jpg"
                        upload_file(r2_key, grid_path, "image/jpeg")
                        entry["r2_key"] = r2_key
                    except Exception:
                        pass
                media_out.append(entry)
        elif action == "inspect_video":
            raw_vpath = str(args.get("video_path") or "").strip()
            if not raw_vpath:
                return {
                    "ok": False,
                    "status": "failed",
                    "error_code": "MISSING_VIDEO_PATH",
                    "summary": "inspect_video requires `video_path` inside the project workspace.",
                    "next_step_hint": "Pass video_path='assets/clip.mp4' after ingest_asset.",
                }
            if pdir is None:
                raise ValueError("project_id is required for inspect_video.")
            vpath = _resolve_project_file(pdir, raw_vpath)
            strip_out = (pdir / "qc_reports" / f"video_strip_{vpath.stem}.jpg") if pdir else (work_dir / "video_strip.jpg")
            data, spath, sb64 = vision_edit.inspect_video_strip(vpath, strip_out)
            entry = {
                "inline_base64": sb64,
                "mime_type": "image/jpeg",
                "label": f"video_strip_{vpath.stem}",
            }
            if project_id:
                try:
                    r2_key = f"outputs/{project_id}/qc/video_strip_{vpath.stem}.jpg"
                    upload_file(r2_key, spath, "image/jpeg")
                    entry["r2_key"] = r2_key
                except Exception:
                    pass
            media_out.append(entry)
        elif action == "yt_metadata":
            if not url:
                return {"ok": False, "status": "failed", "error_code": "MISSING_URL", "summary": "yt_metadata requires `url`."}
            data = vision_edit.research_yt_metadata(url)
        elif action == "yt_transcript":
            if not url:
                return {"ok": False, "status": "failed", "error_code": "MISSING_URL", "summary": "yt_transcript requires `url`."}
            data = vision_edit.research_yt_transcript(url)
        elif action == "sea_route":
            origin = args.get("origin")
            destination = args.get("destination")
            if not (isinstance(origin, list) and isinstance(destination, list) and len(origin) == 2 and len(destination) == 2):
                return {
                    "ok": False,
                    "status": "failed",
                    "error_code": "INVALID_COORDS",
                    "summary": "sea_route requires `origin` and `destination` as [lon, lat] arrays.",
                }
            restr = args.get("restrictions") if isinstance(args.get("restrictions"), list) else None
            units = str(args.get("units") or "km")
            fname = Path(str(args.get("filename") or "sea_route.geojson")).name
            if not fname.endswith(".geojson"):
                fname += ".geojson"
            out_geo = workspace.safe_resolve(pdir / "assets", fname) if pdir is not None else (work_dir / fname)
            data = provider_router.compute_sea_route(
                origin=origin,
                destination=destination,
                restrictions=[str(r) for r in restr] if restr is not None else None,
                units=units,
                out_geojson_path=out_geo,
            )
        elif action == "deconstruct_video":
            if not url:
                return {"ok": False, "status": "failed", "error_code": "MISSING_URL", "summary": "deconstruct_video requires `url`."}
            data = vision_edit.deconstruct_video(url, work_dir)
        else:
            return {
                "ok": False,
                "status": "failed",
                "error_code": "BAD_ACTION",
                "summary": (
                    f"Unknown research_and_trends action: `{action}`. Valid: "
                    "web_research, find_real_media, inspect_video, sea_route, yt_transcript, yt_metadata, deconstruct_video."
                ),
                "next_step_hint": "Retry with one of the 7 valid actions listed above.",
            }
    except Exception as exc:
        return {
            "ok": False,
            "status": "failed",
            "error_code": "RESEARCH_FAILED",
            "summary": f"research_and_trends({action}) failed: {str(exc)[:220]}",
            "next_step_hint": "Check URL/query or fall back to Host-Native Web Search / another Tier-1 source.",
        }

    if pdir is not None:
        (pdir / f"research_{action}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    hint = {
        "find_real_media": "Inspect numbered candidates_grid.jpg before calling ingest_asset(items=[...]).",
        "inspect_video": "Read MM:SS stamps on video_strip.jpg + shots[] to pick exact visual.trim_start_s.",
        "web_research": "Feed promising article URLs into research_and_trends(action='find_real_media', url=...).",
    }.get(action, "Use returned findings to ground your treatment and storyboard.")
    data = _to_plain_json(data)
    resp: dict[str, Any] = {
        "ok": bool(data.get("ok", True)),
        "status": "done",
        "summary": f"Completed research `{action}`.",
        "next_step_hint": hint,
        "estimated_cost_usd": estimate_cost_usd(0.25, 0.25, time.monotonic() - t0),
        "data": data,
    }
    if media_out:
        resp["media"] = media_out
    return resp


def media_render_d2_svg(project_id: str, args: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    pdir = workspace.safe_resolve(Path(PROJECTS_MOUNT), project_id)
    sb_file = pdir / "storyboard.json"
    sb = json.loads(sb_file.read_text(encoding="utf-8")) if sb_file.exists() else {}
    req_ids = args.get("scene_ids", "all")
    scenes = sb.get("scenes") or []
    target_scenes = (
        scenes if req_ids == "all" else [s for s in scenes if s.get("id") in set(req_ids or [])]
    )
    rendered: list[dict[str, Any]] = []
    assets_dir = pdir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    for sc in target_scenes:
        sid = str(sc.get("id", "scene"))
        d2_file = pdir / "scenes_src" / f"{sid}.d2"
        d2_inline = (sc.get("visual") or {}).get("d2_source")
        src = d2_file if d2_file.exists() else d2_inline
        if not src:
            continue
        svg_out = assets_dir / f"{sid}.svg"
        res = vision_edit.render_d2_diagram(src, svg_out)
        rendered.append({"scene_id": sid, "svg": str(svg_out), "size_bytes": res["size_bytes"]})
    return {
        "ok": bool(rendered),
        "status": "done" if rendered else "failed",
        "summary": f"Rendered {len(rendered)} D2 SVG diagram(s)."
        if rendered
        else "No D2 sources found.",
        "estimated_cost_usd": estimate_cost_usd(0.5, 0.5, time.monotonic() - t0),
        "worker_duration_s": round(time.monotonic() - t0, 2),
        "data": {"rendered": rendered},
    }


