"""GitHub Actions / Local Job Runner CLI for OneAll Studio ($0 Modal-free compute).

Usage:
    python -m modal_studio.runner_cli --job-id <job_id>
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prepare_local_env(repo_root: Path) -> tuple[Path, Path]:
    """Configure local directories and brain seed before importing workers."""
    os.environ["ONEALL_LOCAL_RUNNER"] = "1"
    projects_dir = Path(os.environ.get("ONEALL_PROJECTS_DIR") or "/tmp/oneall_projects")
    brain_dir = Path(os.environ.get("ONEALL_BRAIN_DIR") or "/tmp/oneall_brain")
    cache_dir = Path(os.environ.get("ONEALL_BRAIN_CACHE_DIR") or "/tmp/oneall_brain_cache")
    remotion_base = Path(
        os.environ.get("ONEALL_REMOTION_BASE") or str(repo_root / "modal_studio" / "remotion_base")
    )

    projects_dir.mkdir(parents=True, exist_ok=True)
    brain_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    os.environ["ONEALL_PROJECTS_DIR"] = str(projects_dir)
    os.environ["ONEALL_BRAIN_DIR"] = str(brain_dir)
    os.environ["ONEALL_REMOTION_BASE"] = str(remotion_base)

    # Seed skills, library, and providers.json from repo's studio_seed/ (0 cost, instant).
    seed_root = repo_root / "studio_seed"
    if seed_root.exists():
        for item in seed_root.iterdir():
            dest = brain_dir / item.name
            if item.is_dir():
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                shutil.copytree(item, dest)
            elif item.is_file():
                shutil.copy2(item, dest)

    # Link cached model weights directory into brain_dir/cache.
    brain_cache_link = brain_dir / "cache"
    if brain_cache_link.is_symlink() or brain_cache_link.exists():
        if brain_cache_link.is_symlink():
            brain_cache_link.unlink()
        elif brain_cache_link.is_dir():
            shutil.rmtree(brain_cache_link, ignore_errors=True)
        else:
            brain_cache_link.unlink()
    try:
        brain_cache_link.symlink_to(cache_dir, target_is_directory=True)
    except OSError:
        # Windows fallback without symlink privilege.
        brain_cache_link.mkdir(parents=True, exist_ok=True)

    return projects_dir, brain_dir


def _run_exec_compute_local(
    projects_dir: Path,
    brain_dir: Path,
    project_id: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Run exec_compute (media/visual/sandbox) safely on the GitHub Actions runner."""
    from modal_studio.engines import net_safety, workspace

    t0 = time.monotonic()
    pdir = (
        workspace.safe_resolve(projects_dir, project_id)
        if project_id
        else projects_dir
    )
    pdir.mkdir(parents=True, exist_ok=True)

    tier = str(args.get("tier") or "media").lower()
    command = str(args.get("command") or "").strip()
    script_code = str(args.get("script") or "").strip()
    timeout_s = min(300, max(10, int(args.get("timeout_s") or 180)))
    raw_pkgs = args.get("install_packages") or args.get("pip_packages") or []
    pip_packages = [str(p).strip() for p in raw_pkgs if str(p).strip()]

    if not command and not script_code:
        return {
            "ok": False,
            "status": "failed",
            "error_code": "MISSING_COMMAND",
            "summary": "exec_compute requires `command` or `script`.",
        }

    sanitized_env = net_safety.build_sanitized_exec_env()
    sanitized_env["ONEALL_PROJECTS_DIR"] = str(projects_dir)
    sanitized_env["ONEALL_BRAIN_DIR"] = str(brain_dir)
    sanitized_env["PROJECT_DIR"] = str(pdir)

    extra_py_dir: Path | None = None
    if pip_packages:
        extra_py_dir = Path(tempfile.mkdtemp(prefix="oneall_sandbox_pkgs_"))
        uv_bin = shutil.which("uv")
        if uv_bin:
            install_cmd = [uv_bin, "pip", "install", "--target", str(extra_py_dir), *pip_packages]
        else:
            install_cmd = [sys.executable, "-m", "pip", "install", "--target", str(extra_py_dir), *pip_packages]
        inst = subprocess.run(install_cmd, capture_output=True, text=True, timeout=180, env=sanitized_env)
        if inst.returncode != 0:
            shutil.rmtree(extra_py_dir, ignore_errors=True)
            return {
                "ok": False,
                "status": "failed",
                "error_code": "PIP_INSTALL_FAILED",
                "summary": f"pip install failed: {(inst.stderr or inst.stdout)[-400:]}",
            }
        prev_pp = sanitized_env.get("PYTHONPATH", "")
        sanitized_env["PYTHONPATH"] = f"{extra_py_dir}{os.pathsep}{prev_pp}" if prev_pp else str(extra_py_dir)

    tmp_script: Path | None = None
    try:
        if script_code:
            lang = str(args.get("language") or "python").lower()
            suffix = ".mjs" if lang in ("node", "js", "javascript") else (".sh" if lang == "bash" else ".py")
            tmp_script = pdir / f"_exec_tmp_{int(time.time() * 1000)}{suffix}"
            tmp_script.write_text(script_code, encoding="utf-8")
            if suffix == ".py":
                run_cmd: Any = [sys.executable, str(tmp_script)]
                use_shell = False
            elif suffix == ".mjs":
                run_cmd = ["node", str(tmp_script)]
                use_shell = False
            else:
                run_cmd = ["bash", str(tmp_script)]
                use_shell = False
        else:
            run_cmd = command
            use_shell = True

        proc = subprocess.run(
            run_cmd,
            shell=use_shell,
            cwd=str(pdir),
            env=sanitized_env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        dur = round(time.monotonic() - t0, 2)
        stdout_tail = (proc.stdout or "")[-4000:]
        stderr_tail = (proc.stderr or "")[-2000:]
        return {
            "ok": proc.returncode == 0,
            "status": "done" if proc.returncode == 0 else "failed",
            "summary": f"exec_compute({tier}) exited {proc.returncode} in {dur}s.",
            "worker_duration_s": dur,
            "data": {
                "returncode": proc.returncode,
                "stdout": stdout_tail,
                "stderr": stderr_tail,
                "tier": tier,
            },
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "status": "failed",
            "error_code": "EXEC_TIMEOUT",
            "summary": f"exec_compute({tier}) timed out after {timeout_s}s.",
        }
    finally:
        if tmp_script and tmp_script.exists():
            tmp_script.unlink(missing_ok=True)
        if extra_py_dir and extra_py_dir.exists():
            shutil.rmtree(extra_py_dir, ignore_errors=True)


def execute_tool_locally(
    tool_name: str,
    args: dict[str, Any],
    project_id: str,
    projects_dir: Path,
    brain_dir: Path,
) -> dict[str, Any]:
    """Dispatch any of the 13 studio tools directly inside the local/GitHub runner."""
    from modal_studio.config import VOICE_PRESETS
    from modal_studio.engines import choreography, otio_builder, qc_gate, workspace

    if tool_name == "studio_knowledge":
        res = workspace.handle_studio_knowledge(brain_dir, args)
        res.pop("mutated", None)
        return res

    if tool_name == "project_workspace":
        res = workspace.handle_project_workspace(projects_dir, args)
        res.pop("mutated", None)
        return res

    if tool_name == "timeline_otio":
        action = str(args.get("action") or "validate")
        if action == "preflight":
            from modal_studio.workers import studio_visual

            return studio_visual.visual_preflight(project_id, args)
        pdir = workspace.safe_resolve(projects_dir, project_id)
        if action == "storyboard_board":
            page_hint = args.get("page")
            return workspace.render_storyboard_board(
                pdir, page_hint=int(page_hint) if page_hint is not None else None
            )
        if action == "overview":
            sb = args.get("storyboard")
            return otio_builder.render_timeline_overview_map(pdir, sb if isinstance(sb, dict) else None)
        if action == "lint_script":
            sb = args.get("storyboard")
            if sb is None and (pdir / "storyboard.json").exists():
                sb = json.loads((pdir / "storyboard.json").read_text(encoding="utf-8"))
            research = (pdir / "research.md").read_text(encoding="utf-8") if (pdir / "research.md").exists() else ""
            choreo_obj = (
                json.loads((pdir / "choreography.json").read_text(encoding="utf-8"))
                if (pdir / "choreography.json").exists()
                else None
            )
            script_md = (
                (pdir / "storyboard.md").read_text(encoding="utf-8")
                if (pdir / "storyboard.md").exists()
                else ((pdir / "script.md").read_text(encoding="utf-8") if (pdir / "script.md").exists() else "")
            )
            manifest_fp = pdir / "assets" / "manifest.json"
            manifest_obj = json.loads(manifest_fp.read_text(encoding="utf-8")) if manifest_fp.exists() else None
            lint = qc_gate.lint_script(
                sb or {}, research, choreography=choreo_obj, script_md=script_md, asset_manifest=manifest_obj
            )
            return {
                "ok": lint["passed"],
                "status": "done",
                "summary": f"Gate 1 lint passed={lint['passed']} ({len(lint['errors'])} errors, {len(lint['warnings'])} warnings).",
                "data": lint,
            }
        if action == "compile_score":
            comp = choreography.compile_choreography(pdir, args.get("choreography"))
            return {
                "ok": True,
                "status": "done",
                "summary": f"Compiled choreography ({comp['beat_count']} beats, {comp['sfx_count']} SFX).",
                "data": comp,
            }
        if action in ("build", "apply_jl_cut"):
            sb = args.get("storyboard")
            if sb is not None:
                pdir.mkdir(parents=True, exist_ok=True)
                (pdir / "storyboard.json").write_text(
                    json.dumps(sb, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            elif (pdir / "storyboard.json").exists():
                sb = json.loads((pdir / "storyboard.json").read_text(encoding="utf-8"))
            return otio_builder.build_otio_timeline(pdir, sb or {}, float(args.get("jl_cut_seconds", 0.4)))
        if action == "validate":
            return otio_builder.validate_otio_timeline(pdir)
        return {"ok": False, "status": "failed", "summary": f"Unknown timeline_otio action: {action}"}

    if tool_name == "audio_and_timing":
        if str(args.get("action") or "") == "list_voices":
            return {
                "ok": True,
                "status": "done",
                "summary": "Available torch-free TTS voices: vieneu (VN/EN-VI) and kokoro (multilingual).",
                "data": {"voices": VOICE_PRESETS},
            }
        from modal_studio.workers import studio_media

        return studio_media.media_audio_pipeline(project_id, args)

    if tool_name == "ingest_asset":
        from modal_studio.workers import studio_media

        res = studio_media.media_ingest_asset(project_id, args)
        # Pre-generate Asset Board page 1 so Worker can serve inspect_image_grid(path="assets") in <200ms!
        if res.get("ok") and project_id:
            try:
                workspace.handle_project_workspace(
                    projects_dir,
                    {"action": "inspect_image_grid", "project_id": project_id, "path": "assets"},
                )
            except Exception:
                pass
        return res

    if tool_name == "fetch_or_call_media":
        from modal_studio.workers import studio_media

        return studio_media.media_fetch_media(project_id, args)

    if tool_name == "research_and_trends":
        if str(args.get("action") or "") == "capture_webpage":
            from modal_studio.workers import studio_visual

            return studio_visual.visual_capture_webpage(project_id, args)
        from modal_studio.workers import studio_media

        return studio_media.media_research_and_trends(project_id, args)

    if tool_name == "preview_frames":
        from modal_studio.workers import studio_visual

        return studio_visual.visual_preview_frames(project_id, args)

    if tool_name == "render_scenes":
        engine = str(args.get("engine") or "remotion")
        if engine == "d2_svg":
            from modal_studio.workers import studio_media

            return studio_media.media_render_d2_svg(project_id, args)
        from modal_studio.workers import studio_visual

        return studio_visual.visual_render_scenes(project_id, args)

    if tool_name == "assemble_and_master":
        from modal_studio.workers import studio_media

        return studio_media.media_assemble_and_master(project_id, args)

    if tool_name == "qc_and_publish":
        from modal_studio import r2_storage
        from modal_studio.workers import studio_media

        if str(args.get("action") or "") == "publish":
            dna_fp = projects_dir / "_recent_dna.json"
            try:
                r2_storage.download_file("projects/_recent_dna.json", dna_fp)
            except Exception:
                pass
            res = studio_media.media_qc_publish(project_id, args)
            if dna_fp.exists():
                try:
                    r2_storage.upload_file("projects/_recent_dna.json", dna_fp, content_type="application/json")
                except Exception:
                    pass
            return res
        return studio_media.media_qc_audit(project_id, args)

    if tool_name == "exec_compute":
        return _run_exec_compute_local(projects_dir, brain_dir, project_id, args)

    return {
        "ok": False,
        "status": "failed",
        "error_code": "UNKNOWN_TOOL",
        "summary": f"Unknown tool: `{tool_name}`.",
    }


def _upload_json(r2_key: str, payload: dict[str, Any]) -> None:
    from modal_studio import r2_storage

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    r2_storage.upload_bytes(r2_key, data, content_type="application/json")


def run_job(job_id: str, repo_root: Path) -> int:
    projects_dir, brain_dir = _prepare_local_env(repo_root)
    from modal_studio import r2_storage
    from modal_studio.engines import run_trace

    req_key = f"jobs/{job_id}/request.json"
    status_key = f"jobs/{job_id}/status.json"
    result_key = f"jobs/{job_id}/result.json"

    gh_run_id = os.environ.get("GITHUB_RUN_ID", "")
    gh_repo = os.environ.get("GITHUB_REPOSITORY", "")
    gh_run_url = (
        f"https://github.com/{gh_repo}/actions/runs/{gh_run_id}"
        if gh_repo and gh_run_id
        else ""
    )

    tmp_req = Path(tempfile.mkdtemp(prefix=f"oneall_job_{job_id}_")) / "request.json"
    try:
        r2_storage.download_file(req_key, tmp_req)
        job_req = json.loads(tmp_req.read_text(encoding="utf-8"))
    except Exception as exc:
        err_res = {
            "ok": False,
            "status": "failed",
            "job_id": job_id,
            "error_code": "JOB_REQUEST_MISSING",
            "summary": f"Failed to load job request `{req_key}` from R2: {exc}",
            "estimated_cost_usd": 0.0,
        }
        try:
            _upload_json(result_key, err_res)
            _upload_json(status_key, {"job_id": job_id, "status": "failed", "updated_at": _utc_now(), "github_run_url": gh_run_url})
        except Exception:
            pass
        print(f"Job `{job_id}` failed during request download (details stored privately in R2).", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(tmp_req.parent, ignore_errors=True)

    tool_name = str(job_req.get("tool") or "")
    args = job_req.get("args") if isinstance(job_req.get("args"), dict) else {}
    project_id = str(job_req.get("project_id") or args.get("project_id") or "")

    t0_utc = _utc_now()
    t0_mono = time.monotonic()
    _upload_json(
        status_key,
        {
            "job_id": job_id,
            "tool": tool_name,
            "project_id": project_id,
            "status": "running",
            "started_at": t0_utc,
            "updated_at": t0_utc,
            "github_run_id": gh_run_id,
            "github_run_url": gh_run_url,
        },
    )

    # Pull custom brain/providers.json from R2 if user uploaded one.
    try:
        r2_storage.download_file("brain/providers.json", brain_dir / "providers.json")
    except Exception:
        pass

    before_snapshot: dict[str, tuple[int, float]] = {}
    if project_id:
        try:
            skip_p = _sync_skip_prefixes_for_tool(tool_name, args)
            before_snapshot = r2_storage.sync_project_down(project_id, projects_dir, skip_prefixes=skip_p)
        except Exception:
            print(f"WARN: sync_project_down failed for job `{job_id}`.", file=sys.stderr)

    try:
        res = execute_tool_locally(tool_name, args, project_id, projects_dir, brain_dir)
        if not isinstance(res, dict):
            res = {"ok": True, "status": "done", "summary": "Done.", "data": {"result": res}}
    except Exception as exc:
        tb = traceback.format_exc()[-1200:]
        res = {
            "ok": False,
            "status": "failed",
            "error_code": "RUNNER_EXCEPTION",
            "summary": f"{tool_name} failed on GitHub runner: {str(exc)[:360]}",
            "data": {"traceback_tail": tb},
        }

    elapsed_s = round(time.monotonic() - t0_mono, 2)
    res["job_id"] = job_id
    res["estimated_cost_usd"] = 0.0
    res.setdefault("status", "done" if res.get("ok") else "failed")
    if isinstance(res.get("data"), dict):
        res["data"].setdefault("compute_backend", "github_actions")
        res["data"].setdefault("worker_duration_s", elapsed_s)
    res.pop("worker_duration_s", None)

    if project_id:
        try:
            run_trace.append_trace_event(
                projects_dir,
                project_id,
                {
                    "ts_start_utc": t0_utc,
                    "ts_end_utc": _utc_now(),
                    "duration_s": elapsed_s,
                    "worker_duration_s": elapsed_s,
                    "tool": tool_name,
                    "detail": run_trace.extract_tool_detail(tool_name, args),
                    "event": "done",
                    "status": str(res.get("status") or "done"),
                    "ok": bool(res.get("ok", True)),
                    "estimated_cost_usd": 0.0,
                    "job_id": job_id,
                    "summary": str(res.get("summary") or ""),
                },
            )
        except Exception:
            pass
        try:
            sync_stats = r2_storage.sync_project_up(project_id, projects_dir, before_snapshot)
            print(f"Synced job `{job_id}` to R2 (uploaded={sync_stats.get('uploaded', 0)}, deleted={sync_stats.get('deleted', 0)})")
        except Exception:
            print(f"WARN: sync_project_up failed for job `{job_id}`.", file=sys.stderr)

    _upload_json(result_key, res)
    _upload_json(
        status_key,
        {
            "job_id": job_id,
            "tool": tool_name,
            "project_id": project_id,
            "status": res["status"],
            "ok": bool(res.get("ok")),
            "duration_s": elapsed_s,
            "finished_at": _utc_now(),
            "updated_at": _utc_now(),
            "github_run_id": gh_run_id,
            "github_run_url": gh_run_url,
            "summary": str(res.get("summary") or "")[:240],
        },
    )
    print(f"Completed job `{job_id}` ({tool_name}): ok={res.get('ok')} in {elapsed_s}s")
    return 0 if res.get("ok") else 1


def _sync_skip_prefixes_for_tool(tool_name: str, args: dict[str, Any]) -> tuple[str, ...]:
    """Skip downloading large irrelevant R2 prefixes per tool to save 10-35s per job."""
    action = str(args.get("action") or "").lower()
    if tool_name == "fetch_or_call_media":
        return ("assets/", "scenes_cache/", "audio/", "final.mp4", "preview.mp4", "qc_reports/")
    if tool_name == "research_and_trends":
        if action == "inspect_video":
            return ("scenes_cache/", "audio/", "final.mp4", "preview.mp4", "qc_reports/")
        return ("assets/", "scenes_cache/", "audio/", "final.mp4", "preview.mp4", "qc_reports/")
    if tool_name == "ingest_asset":
        return ("scenes_cache/", "audio/", "final.mp4", "preview.mp4", "qc_reports/")
    if tool_name == "audio_and_timing":
        return ("scenes_cache/", "final.mp4", "preview.mp4", "qc_reports/")
    if tool_name == "timeline_otio":
        if action == "preflight":
            return ("scenes_cache/", "final.mp4", "preview.mp4", "qc_reports/", "audio/seg_cache/")
        if action == "storyboard_board":
            return ("scenes_cache/", "final.mp4", "preview.mp4", "audio/")
        return ("scenes_cache/", "final.mp4", "preview.mp4", "audio/seg_cache/")
    if tool_name == "preview_frames":
        return ("scenes_cache/", "final.mp4", "preview.mp4", "qc_reports/", "audio/seg_cache/")
    if tool_name == "assemble_and_master":
        return ("audio/seg_cache/", "qc_reports/")
    if tool_name == "qc_and_publish":
        if action == "audit":
            return ("scenes_cache/", "audio/seg_cache/", "assets/")
        return ("scenes_cache/", "audio/seg_cache/")
    return ()


def _download_json(r2_key: str) -> dict[str, Any]:
    from modal_studio import r2_storage

    td = Path(tempfile.mkdtemp(prefix="oneall_dljson_"))
    try:
        fp = td / "obj.json"
        r2_storage.download_file(r2_key, fp)
        return json.loads(fp.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(td, ignore_errors=True)


def _write_github_output(pairs: dict[str, str]) -> None:
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if not gh_out:
        return
    with Path(gh_out).open("a", encoding="utf-8") as fh:
        for k, v in pairs.items():
            fh.write(f"{k}={v}\n")


def compute_matrix_chunks(
    remotion_items: list[dict[str, Any]],
    fps: int,
    job_id: str,
    max_workers: int = 6,
    min_chunk_frames: int = 120,
) -> list[dict[str, Any]]:
    """Split Remotion scenes into 1..max_workers balanced frame-range chunks for GitHub Actions Matrix."""
    if not remotion_items:
        return []
    scene_frames: list[tuple[dict[str, Any], int]] = []
    total_frames = 0
    for item in remotion_items:
        dur_s = max(0.5, float(item["scene"].get("duration_s", 3.0) or 3.0))
        nf = max(4, int(round(dur_s * fps)))
        scene_frames.append((item, nf))
        total_frames += nf

    chunks: list[dict[str, Any]] = []
    cid_idx = 0

    # Short single scene (<= 8s @ 30fps): 1 chunk avoids unnecessary runner overhead.
    if len(scene_frames) == 1 and total_frames <= min_chunk_frames * 2:
        item, nf = scene_frames[0]
        chunks.append(
            {
                "chunk_id": "c00",
                "scene_id": item["id"],
                "scene_hash": item["scene_hash"],
                "scene": item["scene"],
                "start_frame": 0,
                "end_frame": nf - 1,
                "total_frames": nf,
                "part_index": 0,
                "total_parts": 1,
                "out_r2_key": f"jobs/{job_id}/chunks/c00.ts",
            }
        )
        return chunks

    # Allocate chunk counts across scenes proportionally up to max_workers.
    n_scenes = len(scene_frames)
    if n_scenes >= max_workers:
        # 1 whole-scene chunk per scene (GitHub Matrix caps parallel concurrency smoothly).
        alloc = [1] * n_scenes
    else:
        remaining = max_workers - n_scenes
        alloc = [1] * n_scenes
        # Iteratively grant extra chunks to the scene with the largest frames-per-chunk >= min_chunk_frames.
        while remaining > 0:
            best_i = -1
            best_load = 0.0
            for i, (_item, nf) in enumerate(scene_frames):
                next_parts = alloc[i] + 1
                if nf / next_parts >= min_chunk_frames and (nf / alloc[i]) > best_load:
                    best_load = nf / alloc[i]
                    best_i = i
            if best_i < 0:
                break
            alloc[best_i] += 1
            remaining -= 1

    for (item, nf), parts in zip(scene_frames, alloc):
        base_len = nf // parts
        for p in range(parts):
            f0 = p * base_len
            f1 = (nf - 1) if p == parts - 1 else ((p + 1) * base_len - 1)
            cid = f"c{cid_idx:02d}"
            cid_idx += 1
            chunks.append(
                {
                    "chunk_id": cid,
                    "scene_id": item["id"],
                    "scene_hash": item["scene_hash"],
                    "scene": item["scene"],
                    "start_frame": f0,
                    "end_frame": f1,
                    "total_frames": nf,
                    "part_index": p,
                    "total_parts": parts,
                    "out_r2_key": f"jobs/{job_id}/chunks/{cid}.ts",
                }
            )
    return chunks


def matrix_plan(job_id: str, repo_root: Path) -> int:
    """Matrix Phase 1 (init): pre-bundle Webpack ONCE to R2 and emit balanced chunk matrix."""
    projects_dir, brain_dir = _prepare_local_env(repo_root)
    from modal_studio import r2_storage
    from modal_studio.config import (
        infer_aspect_from_storyboard,
        infer_default_profile_and_safe_zone,
    )
    from modal_studio.engines import visual_utils, workspace
    from modal_studio.workers import studio_visual

    req_key = f"jobs/{job_id}/request.json"
    status_key = f"jobs/{job_id}/status.json"
    plan_key = f"jobs/{job_id}/plan.json"
    result_key = f"jobs/{job_id}/result.json"

    gh_run_id = os.environ.get("GITHUB_RUN_ID", "")
    gh_repo = os.environ.get("GITHUB_REPOSITORY", "")
    gh_run_url = f"https://github.com/{gh_repo}/actions/runs/{gh_run_id}" if gh_repo and gh_run_id else ""

    t0_utc = _utc_now()
    t0_mono = time.monotonic()

    try:
        job_req = _download_json(req_key)
    except Exception as exc:
        err_res = {
            "ok": False,
            "status": "failed",
            "job_id": job_id,
            "error_code": "JOB_REQUEST_MISSING",
            "summary": f"Failed to load job request `{req_key}`: {exc}",
            "estimated_cost_usd": 0.0,
        }
        _upload_json(result_key, err_res)
        _upload_json(status_key, {"job_id": job_id, "status": "failed", "updated_at": _utc_now(), "github_run_id": gh_run_id, "github_run_url": gh_run_url})
        _write_github_output({"has_chunks": "false", "matrix_json": '{"include":[]}'})
        return 1

    args = job_req.get("args") if isinstance(job_req.get("args"), dict) else {}
    project_id = str(job_req.get("project_id") or args.get("project_id") or "")

    _upload_json(
        status_key,
        {
            "job_id": job_id,
            "tool": "render_scenes",
            "project_id": project_id,
            "status": "running",
            "phase": "matrix_plan",
            "started_at": t0_utc,
            "updated_at": t0_utc,
            "github_run_id": gh_run_id,
            "github_run_url": gh_run_url,
        },
    )

    try:
        r2_storage.sync_project_down(
            project_id,
            projects_dir,
            skip_prefixes=("final.mp4", "preview.mp4", "qc_reports/", "audio/seg_cache/"),
        )
        pdir = workspace.safe_resolve(projects_dir, project_id)
        sb, dt, words, beats, visemes = studio_visual._load_project_visual_context(pdir)
        scenes = [s for s in (sb.get("scenes") or []) if isinstance(s, dict)]
        if not scenes:
            raise ValueError("storyboard.scenes is empty.")

        req_ids = args.get("scene_ids", "all")
        if isinstance(req_ids, list) and req_ids:
            target_set = set(map(str, req_ids))
            scenes = [s for s in scenes if str(s.get("id")) in target_set]

        resolution = str(args.get("resolution", "draft_480p"))
        default_engine = str(args.get("engine", "remotion"))
        force = bool(args.get("force", False))
        aspect = infer_aspect_from_storyboard(sb)
        fps = int(sb.get("fps", 30))
        _, safe_zone = infer_default_profile_and_safe_zone(sb)
        logical_w, logical_h, remotion_scale = visual_utils.resolve_logical_and_scale(resolution, aspect)

        cache_dir = pdir / "scenes_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        scenes_src = pdir / "scenes_src"
        shared_digest = visual_utils.compute_shared_modules_digest(scenes_src)

        cached_scenes: list[dict[str, Any]] = []
        remotion_todo: list[dict[str, Any]] = []
        other_engine_scenes: list[dict[str, Any]] = []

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
            scene_engine = str(visual_cfg.get("engine") or default_engine or "remotion")
            h_val = visual_utils.compute_scene_hash(
                s, dt, src_blob, resolution, scene_engine, shared_digest=shared_digest
            )
            out_mp4 = cache_dir / f"{sid}_{h_val}.mp4"
            if not force and out_mp4.exists() and out_mp4.stat().st_size > 1024:
                cached_scenes.append(
                    {
                        "scene_id": sid,
                        "hash": h_val,
                        "engine": scene_engine,
                        "cache_hit": True,
                        "size_bytes": out_mp4.stat().st_size,
                    }
                )
                continue
            item = {"id": sid, "scene": s, "scene_hash": h_val, "engine": scene_engine}
            if scene_engine == "remotion":
                remotion_todo.append(item)
            else:
                other_engine_scenes.append(item)

        bundle_digest = ""
        bundle_r2_key = ""
        bundle_excludes_public = False
        chunks: list[dict[str, Any]] = []

        if remotion_todo:
            coord_tmp = Path(tempfile.mkdtemp(prefix=f"oneall_mplan_{project_id}_"))
            try:
                bundle_digest = studio_visual._compute_bundle_cache_digest(pdir)
                studio_visual._get_or_build_project_bundle(pdir, coord_tmp, persist_to_volume=True)
                bundle_dir = pdir / ".bundle_cache" / bundle_digest
                if not (bundle_dir / "index.html").exists():
                    raise RuntimeError("Pre-bundle failed to produce index.html.")
                bundle_r2_key = f"jobs/{job_id}/bundle.tar.gz"
                bundle_excludes_public = (bundle_dir / "public").is_dir()
                r2_storage.upload_dir_tar_gz(
                    bundle_r2_key,
                    bundle_dir,
                    exclude_top_level=("public",) if bundle_excludes_public else (),
                )
            finally:
                shutil.rmtree(coord_tmp, ignore_errors=True)

            chunks = compute_matrix_chunks(remotion_todo, fps=fps, job_id=job_id, max_workers=18)

        plan_obj = {
            "job_id": job_id,
            "project_id": project_id,
            "args": args,
            "resolution": resolution,
            "aspect": aspect,
            "fps": fps,
            "safe_zone": safe_zone,
            "logical_w": logical_w,
            "logical_h": logical_h,
            "remotion_scale": remotion_scale,
            "bundle_digest": bundle_digest,
            "bundle_r2_key": bundle_r2_key,
            "bundle_excludes_public": bundle_excludes_public,
            "cached_scenes": cached_scenes,
            "remotion_scenes": [
                {"scene_id": it["id"], "scene_hash": it["scene_hash"]} for it in remotion_todo
            ],
            "other_engine_scenes": other_engine_scenes,
            "chunks": chunks,
            "started_at": t0_utc,
            "plan_duration_s": round(time.monotonic() - t0_mono, 2),
        }
        _upload_json(plan_key, plan_obj)

        matrix_include = [{"chunk_id": c["chunk_id"]} for c in chunks]
        _write_github_output(
            {
                "has_chunks": "true" if chunks else "false",
                "matrix_json": json.dumps({"include": matrix_include}, separators=(",", ":")),
            }
        )
        _upload_json(
            status_key,
            {
                "job_id": job_id,
                "tool": "render_scenes",
                "project_id": project_id,
                "status": "running",
                "phase": "matrix_render" if chunks else "matrix_finalize",
                "chunks": len(chunks),
                "cached_scenes": len(cached_scenes),
                "started_at": t0_utc,
                "updated_at": _utc_now(),
                "github_run_id": gh_run_id,
                "github_run_url": gh_run_url,
            },
        )
        print(f"Matrix plan ready for `{job_id}`: {len(chunks)} chunk(s), {len(cached_scenes)} cached scene(s).")
        return 0
    except Exception as exc:
        tb = traceback.format_exc()[-1200:]
        err_res = {
            "ok": False,
            "status": "failed",
            "job_id": job_id,
            "error_code": "MATRIX_PLAN_FAILED",
            "summary": f"render_scenes plan failed: {str(exc)[:360]}",
            "estimated_cost_usd": 0.0,
            "data": {"traceback_tail": tb, "compute_backend": "github_actions"},
        }
        _upload_json(result_key, err_res)
        _upload_json(status_key, {"job_id": job_id, "status": "failed", "updated_at": _utc_now(), "github_run_id": gh_run_id, "github_run_url": gh_run_url, "summary": err_res["summary"]})
        _write_github_output({"has_chunks": "false", "matrix_json": '{"include":[]}'})
        print(f"Matrix plan failed for `{job_id}` (details stored privately in R2).", file=sys.stderr)
        return 1


def matrix_chunk(job_id: str, chunk_id: str, repo_root: Path) -> int:
    """Matrix Phase 2 (parallel worker): render 1 frame-range chunk using pre-built bundle from R2."""
    projects_dir, _brain_dir = _prepare_local_env(repo_root)
    from modal_studio import r2_storage
    from modal_studio.engines import workspace
    from modal_studio.workers import studio_visual

    t0 = time.monotonic()
    plan = _download_json(f"jobs/{job_id}/plan.json")
    project_id = str(plan["project_id"])
    chunk = next((c for c in plan.get("chunks") or [] if c["chunk_id"] == chunk_id), None)
    if not chunk:
        raise RuntimeError(f"Chunk `{chunk_id}` not found in jobs/{job_id}/plan.json")

    # Skip heavy unrelated dirs on chunk workers for ultra-fast sync.
    r2_storage.sync_project_down(
        project_id,
        projects_dir,
        skip_prefixes=("scenes_cache/", "qc_reports/", "final.mp4", "preview.mp4", "audio/seg_cache/"),
    )
    pdir = workspace.safe_resolve(projects_dir, project_id)
    _sb, dt, words, beats, visemes = studio_visual._load_project_visual_context(pdir)

    bundle_digest = str(plan["bundle_digest"])
    bundle_dir = pdir / ".bundle_cache" / bundle_digest
    r2_storage.download_dir_tar_gz(str(plan["bundle_r2_key"]), bundle_dir)
    if plan.get("bundle_excludes_public") or not (bundle_dir / "public").is_dir():
        pub_tmp = Path(tempfile.mkdtemp(prefix=f"oneall_mpub_{chunk_id}_"))
        try:
            pub_src = studio_visual._prepare_public_dir(pdir, pub_tmp)
            # Re-add MapLibre worker JS matching render_helper.mjs ensureMapLibreWorker()
            ml_dist = studio_visual.REMOTION_BASE / "node_modules" / "maplibre-gl" / "dist"
            for cand in ("maplibre-gl-worker.mjs", "maplibre-gl-worker.js", "maplibre-gl-csp-worker.js"):
                wsrc = ml_dist / cand
                if wsrc.exists():
                    shutil.copy2(wsrc, pub_src / "_maplibre_worker.js")
                    break
            pub_dst = bundle_dir / "public"
            if pub_dst.exists():
                shutil.rmtree(pub_dst, ignore_errors=True)
            shutil.move(str(pub_src), str(pub_dst))
        finally:
            shutil.rmtree(pub_tmp, ignore_errors=True)

    out_dir = Path(tempfile.mkdtemp(prefix=f"oneall_mchunk_{chunk_id}_"))
    try:
        out_ts = out_dir / f"{chunk_id}.ts"
        studio_visual.visual_render_oneshot_chunk(
            project_id,
            chunk["scene"],
            dt,
            words,
            beats,
            visemes,
            int(plan["logical_w"]),
            int(plan["logical_h"]),
            int(plan["fps"]),
            str(plan["safe_zone"]),
            int(chunk["start_frame"]),
            int(chunk["end_frame"]),
            str(out_ts),
            scale=float(plan["remotion_scale"]),
            shared_bundle_rel=f".bundle_cache/{bundle_digest}",
        )
        if not out_ts.exists() or out_ts.stat().st_size < 1024:
            raise RuntimeError(f"Chunk `{chunk_id}` produced empty output.")
        r2_storage.upload_file(str(chunk["out_r2_key"]), out_ts, content_type="video/mp2t")
        dur_s = round(time.monotonic() - t0, 2)
        _upload_json(
            f"jobs/{job_id}/chunks/{chunk_id}.json",
            {
                "ok": True,
                "chunk_id": chunk_id,
                "scene_id": chunk["scene_id"],
                "size_bytes": out_ts.stat().st_size,
                "duration_s": dur_s,
            },
        )
        print(f"Matrix chunk `{chunk_id}` ({chunk['scene_id']} f{chunk['start_frame']}-{chunk['end_frame']}) done in {dur_s}s.")
        return 0
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def matrix_finalize(job_id: str, repo_root: Path, chunks_outcome: str = "success") -> int:
    """Matrix Phase 3 (stitch + optional auto_assemble + audit + R2 sync + temp cleanup)."""
    from concurrent.futures import ThreadPoolExecutor

    projects_dir, brain_dir = _prepare_local_env(repo_root)
    from modal_studio import r2_storage
    from modal_studio.engines import run_trace, workspace

    status_key = f"jobs/{job_id}/status.json"
    result_key = f"jobs/{job_id}/result.json"
    gh_run_id = os.environ.get("GITHUB_RUN_ID", "")
    gh_repo = os.environ.get("GITHUB_REPOSITORY", "")
    gh_run_url = f"https://github.com/{gh_repo}/actions/runs/{gh_run_id}" if gh_repo and gh_run_id else ""

    t0_mono = time.monotonic()
    try:
        plan = _download_json(f"jobs/{job_id}/plan.json")
    except Exception:
        # Plan itself already wrote error result.json.
        return 1

    project_id = str(plan["project_id"])
    args = plan.get("args") if isinstance(plan.get("args"), dict) else {}
    t0_utc = str(plan.get("started_at") or _utc_now())

    if chunks_outcome not in ("success", "skipped", ""):
        err_res = {
            "ok": False,
            "status": "failed",
            "job_id": job_id,
            "error_code": "MATRIX_CHUNK_FAILED",
            "summary": f"Matrix render chunk failed (outcome={chunks_outcome}). Check GitHub Actions run logs: {gh_run_url}",
            "estimated_cost_usd": 0.0,
            "data": {"compute_backend": "github_actions", "github_run_url": gh_run_url},
        }
        _upload_json(result_key, err_res)
        _upload_json(status_key, {"job_id": job_id, "status": "failed", "updated_at": _utc_now(), "github_run_id": gh_run_id, "github_run_url": gh_run_url, "summary": err_res["summary"]})
        return 1

    before_snapshot = r2_storage.sync_project_down(
        project_id,
        projects_dir,
        skip_prefixes=("final.mp4", "preview.mp4", "qc_reports/", "audio/seg_cache/"),
    )
    pdir = workspace.safe_resolve(projects_dir, project_id)
    cache_dir = pdir / "scenes_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    chunks = plan.get("chunks") or []
    rendered_results: list[dict[str, Any]] = list(plan.get("cached_scenes") or [])

    stitch_tmp = Path(tempfile.mkdtemp(prefix=f"oneall_mstitch_{job_id}_"))
    try:
        # 1. Download all chunk .ts files in parallel (8 threads)
        if chunks:
            def _dl_chunk(c: dict[str, Any]) -> tuple[str, Path]:
                dest = stitch_tmp / f"{c['chunk_id']}.ts"
                r2_storage.download_file(str(c["out_r2_key"]), dest)
                return str(c["chunk_id"]), dest

            dl_map: dict[str, Path] = {}
            with ThreadPoolExecutor(max_workers=min(8, len(chunks))) as pool:
                for cid, local_p in pool.map(_dl_chunk, chunks):
                    dl_map[cid] = local_p

            # 2. Stitch per scene losslessly into scenes_cache/<sid>_<hash>.mp4
            by_scene: dict[str, list[dict[str, Any]]] = {}
            for c in chunks:
                by_scene.setdefault(str(c["scene_id"]), []).append(c)

            for sc in plan.get("remotion_scenes") or []:
                sid = str(sc["scene_id"])
                shash = str(sc["scene_hash"])
                sc_chunks = sorted(by_scene.get(sid, []), key=lambda x: int(x["part_index"]))
                if not sc_chunks:
                    continue
                for old in cache_dir.glob(f"{sid}_*.mp4"):
                    old.unlink(missing_ok=True)
                out_mp4 = cache_dir / f"{sid}_{shash}.mp4"
                concat_txt = stitch_tmp / f"{sid}_chunks.txt"
                concat_txt.write_text(
                    "\n".join(f"file '{dl_map[c['chunk_id']].as_posix()}'" for c in sc_chunks),
                    encoding="utf-8",
                )
                first_ts = dl_map[sc_chunks[0]["chunk_id"]]
                probe_audio = subprocess.run(
                    [
                        "ffprobe", "-v", "error", "-select_streams", "a",
                        "-show_entries", "stream=index", "-of", "csv=p=0", str(first_ts),
                    ],
                    capture_output=True,
                    text=True,
                )
                cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy"]
                if probe_audio.stdout.strip():
                    cmd += ["-bsf:a", "aac_adtstoasc"]
                cmd += ["-movflags", "+faststart", str(out_mp4)]
                subprocess.run(cmd, capture_output=True, check=True)
                rendered_results.append(
                    {
                        "scene_id": sid,
                        "hash": shash,
                        "engine": "remotion",
                        "matrix_chunks": len(sc_chunks),
                        "cache_hit": False,
                        "size_bytes": out_mp4.stat().st_size,
                    }
                )

        # 3. Render any non-Remotion scenes (playwright / ffmpeg / d2) if present
        other_scenes = plan.get("other_engine_scenes") or []
        if other_scenes:
            other_ids = [str(x["id"]) for x in other_scenes]
            other_res = execute_tool_locally(
                "render_scenes",
                {**args, "scene_ids": other_ids},
                project_id,
                projects_dir,
                brain_dir,
            )
            if not other_res.get("ok"):
                raise RuntimeError(f"Non-Remotion scene render failed: {other_res.get('summary')}")

        # 4. Optional Pipeline Batching: auto_assemble -> assemble_and_master + qc_and_publish(audit) on the SAME runner!
        assemble_res: dict[str, Any] | None = None
        audit_res: dict[str, Any] | None = None
        media_refs: list[dict[str, Any]] = []
        if bool(args.get("auto_assemble")):
            from modal_studio.workers import studio_media

            asm_args = args.get("assemble_options") if isinstance(args.get("assemble_options"), dict) else {}
            assemble_res = studio_media.media_assemble_and_master(project_id, {"auto_audit": False, **asm_args})
            if assemble_res.get("ok"):
                audit_res = studio_media.media_qc_audit(project_id, {})
                if isinstance(audit_res.get("media"), list):
                    media_refs = list(audit_res["media"])

        elapsed_s = round(time.monotonic() - t0_mono, 2)
        summary_parts = [
            f"Matrix rendered {len(rendered_results)} scene(s) across {len(chunks)} parallel chunk(s) ($0)."
        ]
        if assemble_res:
            summary_parts.append(str(assemble_res.get("summary") or "Assembled final.mp4."))
        if audit_res:
            summary_parts.append(str(audit_res.get("summary") or "Audit complete."))

        overall_ok = (assemble_res is None or bool(assemble_res.get("ok"))) and (
            audit_res is None or bool(audit_res.get("ok"))
        )

        final_res: dict[str, Any] = {
            "ok": overall_ok,
            "status": "done" if overall_ok else "failed",
            "job_id": job_id,
            "estimated_cost_usd": 0.0,
            "summary": " ".join(summary_parts),
            "next_step_hint": (
                "Inspect Contact Sheet & Audio Chart, then call qc_and_publish(action='publish')."
                if audit_res
                else "Call assemble_and_master to package final.mp4 (or pass auto_assemble=true next time)."
            ),
            "data": {
                "compute_backend": "github_actions_matrix",
                "matrix_chunks": len(chunks),
                "plan_duration_s": plan.get("plan_duration_s"),
                "finalize_duration_s": elapsed_s,
                "scenes": rendered_results,
                **(
                    {"assemble": assemble_res.get("data"), "audit": audit_res.get("data") if audit_res else None}
                    if assemble_res
                    else {}
                ),
            },
        }
        if media_refs:
            final_res["media"] = media_refs

        # Clean up temporary matrix artifacts on R2 in background threads
        cleanup_keys = [str(c["out_r2_key"]) for c in chunks] + [
            f"jobs/{job_id}/chunks/{c['chunk_id']}.json" for c in chunks
        ]
        if plan.get("bundle_r2_key"):
            cleanup_keys.append(str(plan["bundle_r2_key"]))
        if cleanup_keys:
            def _rm(k: str) -> None:
                try:
                    r2_storage.delete_key(k)
                except Exception:
                    pass

            with ThreadPoolExecutor(max_workers=min(8, len(cleanup_keys))) as pool:
                list(pool.map(_rm, cleanup_keys))

        try:
            total_wall_s = round(float(plan.get("plan_duration_s") or 0) + elapsed_s, 2)
            try:
                t_start_dt = datetime.fromisoformat(t0_utc.replace("Z", "+00:00"))
                total_wall_s = max(total_wall_s, round((datetime.now(timezone.utc) - t_start_dt).total_seconds(), 2))
            except Exception:
                pass
            run_trace.append_trace_event(
                projects_dir,
                project_id,
                {
                    "ts_start_utc": t0_utc,
                    "ts_end_utc": _utc_now(),
                    "duration_s": total_wall_s,
                    "tool": "render_scenes",
                    "detail": f"matrix:{len(chunks)}chunks:auto_assemble={bool(args.get('auto_assemble'))}",
                    "event": "done",
                    "status": final_res["status"],
                    "ok": overall_ok,
                    "estimated_cost_usd": 0.0,
                    "job_id": job_id,
                    "summary": final_res["summary"],
                },
            )
        except Exception:
            pass

        sync_stats = r2_storage.sync_project_up(project_id, projects_dir, before_snapshot)
        print(f"Matrix finalize synced `{job_id}` to R2 (uploaded={sync_stats.get('uploaded', 0)}, deleted={sync_stats.get('deleted', 0)})")
        _upload_json(result_key, final_res)
        _upload_json(
            status_key,
            {
                "job_id": job_id,
                "tool": "render_scenes",
                "project_id": project_id,
                "status": final_res["status"],
                "ok": overall_ok,
                "matrix_chunks": len(chunks),
                "finished_at": _utc_now(),
                "updated_at": _utc_now(),
                "github_run_id": gh_run_id,
                "github_run_url": gh_run_url,
                "summary": final_res["summary"][:240],
            },
        )
        return 0 if overall_ok else 1
    except Exception as exc:
        tb = traceback.format_exc()[-1200:]
        err_res = {
            "ok": False,
            "status": "failed",
            "job_id": job_id,
            "error_code": "MATRIX_FINALIZE_FAILED",
            "summary": f"Matrix finalize failed: {str(exc)[:360]}",
            "estimated_cost_usd": 0.0,
            "data": {"traceback_tail": tb, "compute_backend": "github_actions_matrix"},
        }
        _upload_json(result_key, err_res)
        _upload_json(status_key, {"job_id": job_id, "status": "failed", "updated_at": _utc_now(), "github_run_id": gh_run_id, "github_run_url": gh_run_url, "summary": err_res["summary"]})
        print(f"Matrix finalize failed for `{job_id}` (details stored privately in R2).", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(stitch_tmp, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a queued OneAll Studio job on GitHub Actions.")
    parser.add_argument("--job-id", required=True, help="Job ID created by Cloudflare Worker gateway.")
    parser.add_argument(
        "--mode",
        choices=("single", "plan", "chunk", "finalize"),
        default="single",
        help="Execution mode (single tool job or Matrix Fan-Out render phase).",
    )
    parser.add_argument("--chunk-id", default="", help="Chunk ID when --mode=chunk.")
    parser.add_argument("--chunks-outcome", default="success", help="GitHub job outcome when --mode=finalize.")
    args = parser.parse_args()
    repo_root = Path(__file__).resolve().parent.parent
    jid = args.job_id.strip()
    if args.mode == "plan":
        return matrix_plan(jid, repo_root)
    if args.mode == "chunk":
        return matrix_chunk(jid, args.chunk_id.strip(), repo_root)
    if args.mode == "finalize":
        return matrix_finalize(jid, repo_root, args.chunks_outcome.strip())
    return run_job(jid, repo_root)


if __name__ == "__main__":
    raise SystemExit(main())
