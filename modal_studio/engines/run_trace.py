"""Per-project execution tracing (`run_trace.jsonl`), async job correlation, and audit reports."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TRACE_FILENAME = "run_trace.jsonl"
JOB_INDEX_FILENAME = "_job_index.json"
MAX_JOB_INDEX_ENTRIES = 200
MAX_REPORT_STEPS = 80


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _safe_project_dir(projects_root: Path, project_id: str) -> Path | None:
    if not project_id:
        return None
    try:
        from modal_studio.engines import workspace

        norm = workspace._normalize_project_id(str(project_id))
        pdir = workspace.safe_resolve(projects_root, norm)
        return pdir if pdir.exists() and pdir.is_dir() else None
    except Exception:
        return None


def extract_tool_detail(tool_name: str, args: dict[str, Any]) -> str:
    """Return a compact human-readable sub-action description for a tool call."""
    if not isinstance(args, dict):
        return ""
    if tool_name == "project_workspace":
        action = str(args.get("action") or "status")
        if action in ("write_file", "patch_file", "read_file") and args.get("path"):
            return f"{action}:{str(args['path'])[:64]}"
        if action == "batch_write":
            files = args.get("files") if isinstance(args.get("files"), list) else []
            first = [str(f.get("path") or "") for f in files[:3] if isinstance(f, dict)]
            preview = ",".join(p for p in first if p)
            return f"batch_write:{len(files)} files [{preview}]" if preview else f"batch_write:{len(files)} files"
        return action
    if tool_name == "preview_frames":
        mode = str(args.get("mode") or "filmstrip_3beat")
        if mode == "lookdev" and args.get("target_file"):
            return f"{mode}:{str(args['target_file'])[:48]}"
        if mode == "timeline_strip":
            if isinstance(args.get("timestamps_s"), list) and args["timestamps_s"]:
                return f"{mode}:n={len(args['timestamps_s'])}"
            sc = int(args.get("sample_count", 8) or 8)
            return f"{mode}:n={sc}"
        return mode
    if tool_name == "audio_and_timing":
        action = str(args.get("action") or "full_audio_pipeline")
        engine = str(args.get("engine") or "").strip()
        if engine and action in ("tts", "full_audio_pipeline"):
            return f"{action}:{engine}"
        return action
    if tool_name in ("timeline_otio", "research_and_trends", "qc_and_publish"):
        return str(args.get("action") or "")
    if tool_name == "ingest_asset":
        items = args.get("items")
        if isinstance(items, list):
            return f"batch:{len(items)}"
        kind = str(args.get("asset_kind") or "image")
        label = str(args.get("filename") or args.get("source_type") or "asset")
        return f"{kind}:{label[:40]}"
    if tool_name == "render_scenes":
        eng = str(args.get("engine") or "remotion")
        res = str(args.get("resolution") or "final_1080p")
        return f"{eng}:{res}"
    if tool_name == "assemble_and_master":
        prof = str(args.get("delivery_profile") or "social_9x16")
        burn = str(bool(args.get("burn_captions", True))).lower()
        return f"{prof}:captions={burn}"
    if tool_name == "exec_compute":
        tier = str(args.get("tier") or "media")
        return tier
    if tool_name == "fetch_or_call_media":
        kind = str(args.get("kind") or "media")
        q = str(args.get("query") or "")[:32]
        return f"{kind}:{q}" if q else kind
    return str(args.get("action") or "")


def append_trace_event(
    projects_root: Path,
    project_id: str,
    event: dict[str, Any],
) -> bool:
    """Append one compact normalized JSONL record to `<project_id>/run_trace.jsonl`."""
    pdir = _safe_project_dir(projects_root, project_id)
    if pdir is None:
        return False

    cost_raw = event.get("estimated_cost_usd")
    try:
        cost_val = round(max(0.0, float(cost_raw)), 6) if cost_raw is not None else 0.0
    except (TypeError, ValueError):
        cost_val = 0.0

    dur_raw = event.get("duration_s")
    try:
        dur_val = round(max(0.0, float(dur_raw)), 3) if dur_raw is not None else 0.0
    except (TypeError, ValueError):
        dur_val = 0.0

    row: dict[str, Any] = {
        "ts_start_utc": str(event.get("ts_start_utc") or utc_now()),
        "ts_end_utc": str(event.get("ts_end_utc") or utc_now()),
        "duration_s": dur_val,
        "tool": str(event.get("tool") or ""),
        "detail": str(event.get("detail") or "")[:120],
        "event": str(event.get("event") or "done"),
        "status": str(event.get("status") or ("done" if event.get("ok", True) else "failed")),
        "ok": bool(event.get("ok", True)),
        "estimated_cost_usd": cost_val,
        "summary": str(event.get("summary") or "")[:180],
    }
    if event.get("worker_duration_s") is not None:
        try:
            row["worker_duration_s"] = round(max(0.0, float(event["worker_duration_s"])), 2)
        except (TypeError, ValueError):
            pass
    if event.get("job_id"):
        row["job_id"] = str(event["job_id"])

    trace_path = pdir / TRACE_FILENAME
    with trace_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return True


def _load_job_index(projects_root: Path) -> dict[str, dict[str, Any]]:
    idx_path = projects_root / JOB_INDEX_FILENAME
    if not idx_path.exists():
        return {}
    try:
        raw = json.loads(idx_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_job_index(projects_root: Path, index: dict[str, dict[str, Any]]) -> None:
    if len(index) > MAX_JOB_INDEX_ENTRIES:
        ordered = sorted(
            index.items(),
            key=lambda kv: str((kv[1] or {}).get("queued_ts_utc") or ""),
        )
        index = dict(ordered[-MAX_JOB_INDEX_ENTRIES:])
    projects_root.mkdir(parents=True, exist_ok=True)
    idx_path = projects_root / JOB_INDEX_FILENAME
    idx_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")


def register_queued_job(
    projects_root: Path,
    job_id: str,
    project_id: str,
    tool: str,
    detail: str,
    queued_ts_utc: str,
) -> None:
    """Record queued async job metadata in `_job_index.json` and `project_state.json`."""
    if not job_id or not project_id:
        return
    index = _load_job_index(projects_root)
    index[str(job_id)] = {
        "project_id": str(project_id),
        "tool": str(tool),
        "detail": str(detail),
        "queued_ts_utc": str(queued_ts_utc),
        "completed": False,
    }
    _save_job_index(projects_root, index)

    pdir = _safe_project_dir(projects_root, project_id)
    if pdir is not None:
        state_file = pdir / "project_state.json"
        if state_file.exists():
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(state, dict):
                    job_ids = [str(j) for j in (state.get("job_ids") or []) if j]
                    if str(job_id) in job_ids:
                        job_ids.remove(str(job_id))
                    job_ids.append(str(job_id))
                    state["job_ids"] = job_ids[-30:]
                    state["updated_at"] = str(queued_ts_utc)
                    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass


def complete_queued_job(
    projects_root: Path,
    job_id: str,
    res: dict[str, Any],
    finished_ts_utc: str,
    worker_duration_s: float | None = None,
) -> dict[str, Any] | None:
    """Idempotently close out a queued async job and append a `job_done` trace row."""
    if not job_id:
        return None
    index = _load_job_index(projects_root)
    meta = index.get(str(job_id))
    if not isinstance(meta, dict) or meta.get("completed"):
        return None

    queued_ts = str(meta.get("queued_ts_utc") or finished_ts_utc)
    q_dt = _parse_iso(queued_ts)
    f_dt = _parse_iso(finished_ts_utc)
    if q_dt is not None and f_dt is not None:
        wall_duration_s = round(max(0.0, (f_dt - q_dt).total_seconds()), 2)
    else:
        wall_duration_s = round(max(0.0, float(worker_duration_s or 0.0)), 2)

    eff_worker_s = round(max(0.0, float(worker_duration_s)), 2) if worker_duration_s is not None else wall_duration_s

    meta["completed"] = True
    meta["finished_ts_utc"] = str(finished_ts_utc)
    index[str(job_id)] = meta
    _save_job_index(projects_root, index)

    event: dict[str, Any] = {
        "ts_start_utc": queued_ts,
        "ts_end_utc": str(finished_ts_utc),
        "duration_s": wall_duration_s,
        "worker_duration_s": eff_worker_s,
        "tool": str(meta.get("tool") or ""),
        "detail": str(meta.get("detail") or ""),
        "event": "job_done",
        "status": str(res.get("status") or ("done" if res.get("ok", True) else "failed")),
        "ok": bool(res.get("ok", True)),
        "estimated_cost_usd": res.get("estimated_cost_usd", 0.0),
        "job_id": str(job_id),
        "summary": str(res.get("summary") or ""),
    }
    appended = append_trace_event(projects_root, str(meta.get("project_id") or ""), event)
    return event if appended else None


def summarize_project_trace(pdir: Path) -> dict[str, Any]:
    """Build a compact audit summary from `<project_id>/run_trace.jsonl`."""
    trace_path = pdir / TRACE_FILENAME
    empty_phases = {
        "research": False,
        "ingest": False,
        "audio_tts": False,
        "choreography": False,
        "lookdev": False,
        "preflight": False,
        "timeline_strip": False,
        "transition_check": False,
        "render_1080p": False,
        "master": False,
        "audit": False,
        "publish": False,
    }
    if not trace_path.exists():
        return {
            "has_trace": False,
            "event_count": 0,
            "first_ts_utc": None,
            "last_ts_utc": None,
            "total_wall_s": 0.0,
            "total_tool_compute_s": 0.0,
            "ai_idle_or_thinking_s": 0.0,
            "total_cost_usd": 0.0,
            "by_tool": {},
            "retry_signals": {
                "failed_calls": 0,
                "preflight_runs": 0,
                "preview_runs": 0,
                "scene_writes": 0,
                "render_runs": 0,
            },
            "phases_observed": empty_phases,
            "steps": [],
        }

    rows: list[dict[str, Any]] = []
    for line in trace_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except Exception:
            continue

    completed_job_ids = {
        str(r["job_id"]) for r in rows if r.get("event") == "job_done" and r.get("job_id")
    }

    ts_points: list[tuple[datetime, str]] = []
    total_compute_s = 0.0
    total_cost = 0.0
    by_tool: dict[str, dict[str, Any]] = {}
    retry_signals = {
        "failed_calls": 0,
        "preflight_runs": 0,
        "preview_runs": 0,
        "scene_writes": 0,
        "render_runs": 0,
    }
    phases = dict(empty_phases)
    compact_steps: list[dict[str, Any]] = []

    for r in rows:
        ev_type = str(r.get("event") or "done")
        tool = str(r.get("tool") or "")
        detail = str(r.get("detail") or "")
        ok = bool(r.get("ok", True))
        jid = str(r.get("job_id") or "")

        for k in ("ts_start_utc", "ts_end_utc"):
            dt = _parse_iso(r.get(k))
            if dt is not None:
                ts_points.append((dt, str(r[k])))

        if ev_type == "queued":
            # Keep still-pending queued rows in steps list, but never double-count completed jobs.
            if jid and jid not in completed_job_ids:
                compact_steps.append(r)
            continue

        compact_steps.append(r)
        dur_wall = float(r.get("duration_s", 0.0) or 0.0)
        dur_comp = (
            float(r["worker_duration_s"])
            if ev_type == "job_done" and r.get("worker_duration_s") is not None
            else dur_wall
        )
        cost = float(r.get("estimated_cost_usd", 0.0) or 0.0)
        total_compute_s += dur_comp
        total_cost += cost

        bucket = by_tool.setdefault(
            tool, {"calls": 0, "failures": 0, "compute_s": 0.0, "wall_s": 0.0, "cost_usd": 0.0}
        )
        bucket["calls"] += 1
        if not ok:
            bucket["failures"] += 1
            retry_signals["failed_calls"] += 1
        bucket["compute_s"] = round(bucket["compute_s"] + dur_comp, 2)
        bucket["wall_s"] = round(bucket["wall_s"] + dur_wall, 2)
        bucket["cost_usd"] = round(bucket["cost_usd"] + cost, 6)

        # Retry & phase signals
        dlow = detail.lower()
        if tool == "research_and_trends" or "research.md" in dlow:
            phases["research"] = True
        if tool == "ingest_asset":
            phases["ingest"] = True
        if tool == "audio_and_timing" and any(k in dlow for k in ("tts", "full_audio_pipeline")):
            phases["audio_tts"] = True
        if "choreography.json" in dlow or (tool == "timeline_otio" and "compile_score" in dlow):
            phases["choreography"] = True
        if tool == "preview_frames":
            retry_signals["preview_runs"] += 1
            if dlow.startswith("lookdev"):
                phases["lookdev"] = True
            if dlow.startswith("timeline_strip"):
                phases["timeline_strip"] = True
            if dlow.startswith("transition_check"):
                phases["transition_check"] = True
        if tool == "timeline_otio" and "preflight" in dlow:
            retry_signals["preflight_runs"] += 1
            phases["preflight"] = True
        if tool == "project_workspace" and ("scenes_src/" in dlow or dlow.startswith("batch_write")):
            retry_signals["scene_writes"] += 1
        if tool == "render_scenes":
            retry_signals["render_runs"] += 1
            if "1080p" in dlow or "final" in dlow:
                phases["render_1080p"] = True
        if tool == "assemble_and_master":
            phases["master"] = True
        if tool == "qc_and_publish" and dlow == "audit":
            phases["audit"] = True
        if tool == "qc_and_publish" and dlow == "publish":
            phases["publish"] = True

    first_ts_str: str | None = None
    last_ts_str: str | None = None
    total_wall_s = 0.0
    if ts_points:
        ts_points.sort(key=lambda x: x[0])
        first_ts_str = ts_points[0][1]
        last_ts_str = ts_points[-1][1]
        total_wall_s = round(max(0.0, (ts_points[-1][0] - ts_points[0][0]).total_seconds()), 2)

    total_compute_s = round(total_compute_s, 2)
    idle_s = round(max(0.0, total_wall_s - total_compute_s), 2)

    return {
        "has_trace": True,
        "event_count": len(rows),
        "first_ts_utc": first_ts_str,
        "last_ts_utc": last_ts_str,
        "total_wall_s": total_wall_s,
        "total_tool_compute_s": total_compute_s,
        "ai_idle_or_thinking_s": idle_s,
        "total_cost_usd": round(total_cost, 6),
        "by_tool": by_tool,
        "retry_signals": retry_signals,
        "phases_observed": phases,
        "steps": compact_steps[-MAX_REPORT_STEPS:],
    }
