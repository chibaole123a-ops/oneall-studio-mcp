"""Dual-mode Cloudflare R2 helper (boto3 S3 API when credentials exist, else Worker internal)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import quote


def _has_s3_creds() -> bool:
    return bool(
        os.environ.get("R2_ACCESS_KEY_ID")
        and os.environ.get("R2_SECRET_ACCESS_KEY")
        and os.environ.get("R2_ACCOUNT_ID")
    )


def _s3_client() -> Any:
    import boto3

    account_id = os.environ["R2_ACCOUNT_ID"]
    return boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
    )


def _internal_headers() -> dict[str, str]:
    secret = os.environ.get("STUDIO_INTERNAL_SECRET", "")
    return {
        "X-Studio-Internal-Secret": secret,
        "User-Agent": "OneAllStudio-Modal/1.0",
    }


def _worker_url(r2_key: str) -> str:
    base = os.environ.get(
        "WORKER_BASE_URL",
        "https://oneall-studio-mcp.chibaole123a.workers.dev",
    ).rstrip("/")
    clean = r2_key.lstrip("/")
    encoded = "/".join(quote(seg, safe="") for seg in clean.split("/") if seg != "")
    return f"{base}/internal/r2/{encoded}"


def upload_bytes(r2_key: str, data: bytes, content_type: str = "application/octet-stream") -> dict:
    clean_key = r2_key.lstrip("/")
    bucket = os.environ.get("R2_BUCKET_NAME", "oneall-studio-media")
    if _has_s3_creds():
        client = _s3_client()
        client.put_object(Bucket=bucket, Key=clean_key, Body=data, ContentType=content_type)
        return {"ok": True, "mode": "s3", "r2_key": clean_key, "size_bytes": len(data)}

    import time

    import httpx

    headers = {**_internal_headers(), "Content-Type": content_type}
    last_exc: Exception | None = None
    for attempt in range(4):
        try:
            with httpx.Client(timeout=120.0) as client:
                res = client.put(_worker_url(clean_key), content=data, headers=headers)
                if res.status_code >= 500 and attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                res.raise_for_status()
                return {"ok": True, "mode": "worker_internal", "r2_key": clean_key, "size_bytes": len(data)}
        except httpx.TransportError as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"upload_bytes failed for {clean_key}: {last_exc}")


_WORKER_SINGLE_LIMIT_BYTES = 80_000_000
_WORKER_MP_CHUNK_BYTES = 32 * 1024 * 1024


def _worker_mp_base() -> str:
    base = os.environ.get(
        "WORKER_BASE_URL",
        "https://oneall-studio-mcp.chibaole123a.workers.dev",
    ).rstrip("/")
    return f"{base}/internal/r2-mp"


def _upload_file_worker_multipart(
    clean_key: str,
    path: Path,
    content_type: str,
    size: int,
) -> dict[str, Any]:
    """Stream any file >80 MB through Worker native R2 multipart upload in 32 MiB parts."""
    import httpx

    base = _worker_mp_base()
    headers = _internal_headers()
    upload_id = ""
    with httpx.Client(timeout=180.0) as client:
        c_res = client.post(
            f"{base}/create",
            json={"key": clean_key, "content_type": content_type},
            headers=headers,
        )
        c_res.raise_for_status()
        upload_id = str(c_res.json()["upload_id"])
        parts: list[dict[str, Any]] = []
        try:
            with path.open("rb") as fh:
                part_num = 1
                while True:
                    chunk = fh.read(_WORKER_MP_CHUNK_BYTES)
                    if not chunk:
                        break
                    p_res = client.put(
                        f"{base}/part",
                        params={"key": clean_key, "upload_id": upload_id, "part_number": str(part_num)},
                        content=chunk,
                        headers={**headers, "Content-Type": "application/octet-stream", "Content-Length": str(len(chunk))},
                    )
                    p_res.raise_for_status()
                    pdata = p_res.json()
                    parts.append({"partNumber": int(pdata["partNumber"]), "etag": str(pdata["etag"])})
                    part_num += 1
            fin_res = client.post(
                f"{base}/complete",
                json={"key": clean_key, "upload_id": upload_id, "parts": parts},
                headers=headers,
            )
            fin_res.raise_for_status()
            return {"ok": True, "mode": "worker_multipart", "r2_key": clean_key, "size_bytes": size, "parts": len(parts)}
        except Exception:
            if upload_id:
                try:
                    client.post(f"{base}/abort", json={"key": clean_key, "upload_id": upload_id}, headers=headers)
                except Exception:
                    pass
            raise


def upload_file(
    r2_key: str, local_path: str | Path, content_type: str = "application/octet-stream"
) -> dict:
    path = Path(local_path)
    clean_key = r2_key.lstrip("/")
    bucket = os.environ.get("R2_BUCKET_NAME", "oneall-studio-media")
    size = path.stat().st_size
    if _has_s3_creds():
        client = _s3_client()
        client.upload_file(str(path), bucket, clean_key, ExtraArgs={"ContentType": content_type})
        return {"ok": True, "mode": "s3", "r2_key": clean_key, "size_bytes": size}

    if size > _WORKER_SINGLE_LIMIT_BYTES:
        return _upload_file_worker_multipart(clean_key, path, content_type, size)
    import time

    import httpx

    def _iter_file() -> Any:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(262_144)
                if not chunk:
                    break
                yield chunk

    headers = {
        **_internal_headers(),
        "Content-Type": content_type,
        "Content-Length": str(size),
    }
    last_exc: Exception | None = None
    for attempt in range(4):
        try:
            with httpx.Client(timeout=120.0) as client:
                res = client.put(_worker_url(clean_key), content=_iter_file(), headers=headers)
                if res.status_code >= 500 and attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                res.raise_for_status()
                return {"ok": True, "mode": "worker_internal", "r2_key": clean_key, "size_bytes": size}
        except httpx.TransportError as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"upload_file failed for {clean_key}: {last_exc}")


def download_file(r2_key: str, local_path: str | Path) -> Path:
    dest = Path(local_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    clean_key = r2_key.lstrip("/")
    bucket = os.environ.get("R2_BUCKET_NAME", "oneall-studio-media")
    if _has_s3_creds():
        client = _s3_client()
        client.download_file(bucket, clean_key, str(dest))
        return dest

    import time

    import httpx

    last_exc: Exception | None = None
    for attempt in range(4):
        try:
            with httpx.Client(timeout=120.0) as client:
                with client.stream("GET", _worker_url(clean_key), headers=_internal_headers()) as res:
                    if res.status_code >= 500 and attempt < 3:
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    res.raise_for_status()
                    with dest.open("wb") as fh:
                        for chunk in res.iter_bytes(chunk_size=262_144):
                            if chunk:
                                fh.write(chunk)
            return dest
        except httpx.TransportError as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"download_file failed for {clean_key}: {last_exc}")


def delete_key(r2_key: str) -> dict:
    clean_key = r2_key.lstrip("/")
    bucket = os.environ.get("R2_BUCKET_NAME", "oneall-studio-media")
    if _has_s3_creds():
        client = _s3_client()
        client.delete_object(Bucket=bucket, Key=clean_key)
        return {"ok": True, "mode": "s3", "deleted": clean_key}

    import httpx

    with httpx.Client(timeout=30.0) as client:
        res = client.delete(_worker_url(clean_key), headers=_internal_headers())
        res.raise_for_status()
        return {"ok": True, "mode": "worker_internal", "deleted": clean_key}


def generate_presigned_put_url(
    r2_key: str,
    content_type: str = "application/octet-stream",
    expires_in: int = 1800,
) -> dict[str, Any]:
    """Generate a direct R2 S3 Presigned PUT URL for uploads > 100 MB when S3 creds exist."""
    if not _has_s3_creds():
        return {
            "ok": False,
            "configured": False,
            "summary": (
                "Configure R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY in Modal secret "
                "oneall-studio-secrets (create scoped R2 API Token in Cloudflare Dashboard) "
                "to enable >100 MB direct S3 presigned uploads."
            ),
        }
    clean_key = r2_key.lstrip("/")
    bucket = os.environ.get("R2_BUCKET_NAME", "oneall-studio-media")
    client = _s3_client()
    url = client.generate_presigned_url(
        "put_object",
        Params={"Bucket": bucket, "Key": clean_key, "ContentType": content_type},
        ExpiresIn=expires_in,
    )
    return {
        "ok": True,
        "configured": True,
        "mode": "s3_presigned",
        "r2_key": clean_key,
        "upload_url": url,
        "expires_in_s": expires_in,
    }


def _worker_list_url() -> str:
    base = os.environ.get(
        "WORKER_BASE_URL",
        "https://oneall-studio-mcp.chibaole123a.workers.dev",
    ).rstrip("/")
    return f"{base}/internal/r2-list"


def list_keys(prefix: str) -> list[dict[str, Any]]:
    """List all R2 keys under prefix (via boto3 S3 when configured, else Worker /internal/r2-list)."""
    clean_prefix = prefix.lstrip("/")
    bucket = os.environ.get("R2_BUCKET_NAME", "oneall-studio-media")
    if _has_s3_creds():
        client = _s3_client()
        out: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            kw: dict[str, Any] = {"Bucket": bucket, "Prefix": clean_prefix}
            if token:
                kw["ContinuationToken"] = token
            resp = client.list_objects_v2(**kw)
            for obj in resp.get("Contents") or []:
                lm = obj.get("LastModified")
                lm_iso = lm.isoformat() if hasattr(lm, "isoformat") else (str(lm) if lm else "")
                out.append(
                    {
                        "key": obj["Key"],
                        "size": int(obj.get("Size", 0)),
                        "etag": obj.get("ETag", ""),
                        "uploaded": lm_iso,
                    }
                )
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")
        return out

    import httpx

    out = []
    cursor: str | None = None
    with httpx.Client(timeout=60.0) as client:
        while True:
            params: dict[str, str] = {"prefix": clean_prefix}
            if cursor:
                params["cursor"] = cursor
            res = client.get(_worker_list_url(), params=params, headers=_internal_headers())
            res.raise_for_status()
            body = res.json()
            for obj in body.get("objects") or []:
                out.append(
                    {
                        "key": str(obj.get("key") or ""),
                        "size": int(obj.get("size") or 0),
                        "etag": str(obj.get("etag") or ""),
                        "uploaded": str(obj.get("uploaded") or ""),
                    }
                )
            if not body.get("truncated") or not body.get("cursor"):
                break
            cursor = str(body["cursor"])
    return out


_SYNC_SKIP_DIRS = {".bundle_cache", "__pycache__", "node_modules", ".git"}


def _should_skip_sync_rel(rel: str) -> bool:
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    if not parts:
        return True
    for part in parts:
        if part in _SYNC_SKIP_DIRS or part.startswith("_chunks_"):
            return True
    return False


def _guess_content_type(path: Path) -> str:
    ext = path.suffix.lower()
    return {
        ".json": "application/json",
        ".md": "text/markdown; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".ts": "text/plain; charset=utf-8",
        ".tsx": "text/plain; charset=utf-8",
        ".js": "application/javascript",
        ".mjs": "application/javascript",
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".svg": "image/svg+xml",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
        ".ogg": "audio/ogg",
        ".ass": "text/plain; charset=utf-8",
        ".srt": "text/plain; charset=utf-8",
        ".otio": "application/json",
    }.get(ext, "application/octet-stream")


def _parse_iso_ts(val: str) -> float | None:
    if not val:
        return None
    from datetime import datetime

    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def sync_project_down(
    project_id: str,
    projects_root: str | Path,
    *,
    skip_prefixes: tuple[str, ...] = (),
    max_workers: int = 8,
) -> dict[str, tuple[int, float]]:
    """Download R2 objects under projects/<project_id>/ in parallel (8 threads + pooled HTTP).
    Preserves true R2 server upload timestamps via os.utime so mtime checks stay accurate across fresh runners.
    Returns snapshot {rel_path: (size, mtime)} for dirty-file detection on upload."""
    from concurrent.futures import ThreadPoolExecutor

    pdir = Path(projects_root) / project_id
    pdir.mkdir(parents=True, exist_ok=True)
    prefix = f"projects/{project_id}/"
    objs = list_keys(prefix)
    tasks: list[tuple[str, str, Path, float | None]] = []
    for obj in objs:
        key = obj["key"]
        if not key.startswith(prefix):
            continue
        rel = key[len(prefix) :]
        if _should_skip_sync_rel(rel):
            continue
        if skip_prefixes and any(rel.startswith(sp) for sp in skip_prefixes):
            continue
        tasks.append((key, rel, pdir / rel, _parse_iso_ts(str(obj.get("uploaded") or ""))))

    if not tasks:
        return {}

    snapshot: dict[str, tuple[int, float]] = {}
    if _has_s3_creds():
        def _dl_s3(item: tuple[str, str, Path, float | None]) -> tuple[str, tuple[int, float]]:
            k, r, d, ts = item
            download_file(k, d)
            if ts is not None:
                try:
                    os.utime(d, (ts, ts))
                except OSError:
                    pass
            st = d.stat()
            return r, (st.st_size, st.st_mtime)

        with ThreadPoolExecutor(max_workers=min(max_workers, len(tasks))) as pool:
            for r, meta in pool.map(_dl_s3, tasks):
                snapshot[r] = meta
        return snapshot

    import httpx

    limits = httpx.Limits(max_connections=max_workers + 4, max_keepalive_connections=max_workers)
    headers = _internal_headers()
    with httpx.Client(timeout=120.0, limits=limits) as client:
        def _dl_http(item: tuple[str, str, Path, float | None]) -> tuple[str, tuple[int, float]]:
            k, r, d, ts = item
            d.parent.mkdir(parents=True, exist_ok=True)
            with client.stream("GET", _worker_url(k), headers=headers) as res:
                res.raise_for_status()
                with d.open("wb") as fh:
                    for chunk in res.iter_bytes(chunk_size=262_144):
                        if chunk:
                            fh.write(chunk)
            if ts is not None:
                try:
                    os.utime(d, (ts, ts))
                except OSError:
                    pass
            st = d.stat()
            return r, (st.st_size, st.st_mtime)

        with ThreadPoolExecutor(max_workers=min(max_workers, len(tasks))) as pool:
            for r, meta in pool.map(_dl_http, tasks):
                snapshot[r] = meta
    return snapshot


def sync_project_up(
    project_id: str,
    projects_root: str | Path,
    before_snapshot: dict[str, tuple[int, float]] | None = None,
    *,
    max_workers: int = 8,
) -> dict[str, int]:
    """Upload new/modified files under projects_root/<project_id>/ to R2 in parallel (8 threads)."""
    from concurrent.futures import ThreadPoolExecutor

    pdir = Path(projects_root) / project_id
    prefix = f"projects/{project_id}/"
    before = before_snapshot or {}
    to_upload: list[tuple[str, Path, str]] = []
    skipped = 0
    deleted = 0
    current_rels: set[str] = set()

    if pdir.exists():
        for fp in sorted(pdir.rglob("*")):
            if not fp.is_file():
                continue
            rel = fp.relative_to(pdir).as_posix()
            if _should_skip_sync_rel(rel):
                continue
            current_rels.add(rel)
            st = fp.stat()
            prev = before.get(rel)
            if prev is not None and prev[0] == st.st_size and abs(prev[1] - st.st_mtime) < 0.01:
                skipped += 1
                continue
            to_upload.append((f"{prefix}{rel}", fp, _guess_content_type(fp)))

    uploaded = 0
    if to_upload:
        if _has_s3_creds():
            def _up_s3(item: tuple[str, Path, str]) -> int:
                k, fp, ct = item
                upload_file(k, fp, content_type=ct)
                return 1

            with ThreadPoolExecutor(max_workers=min(max_workers, len(to_upload))) as pool:
                uploaded = sum(pool.map(_up_s3, to_upload))
        else:
            import httpx

            limits = httpx.Limits(max_connections=max_workers + 4, max_keepalive_connections=max_workers)
            base_headers = _internal_headers()
            with httpx.Client(timeout=120.0, limits=limits) as client:
                def _up_http(item: tuple[str, Path, str]) -> int:
                    k, fp, ct = item
                    size = fp.stat().st_size
                    if size > _WORKER_SINGLE_LIMIT_BYTES:
                        _upload_file_worker_multipart(k.lstrip("/"), fp, ct, size)
                        return 1

                    def _iter_fp() -> Any:
                        with fp.open("rb") as fh:
                            while True:
                                chunk = fh.read(262_144)
                                if not chunk:
                                    break
                                yield chunk

                    hdrs = {**base_headers, "Content-Type": ct, "Content-Length": str(size)}
                    res = client.put(_worker_url(k), content=_iter_fp(), headers=hdrs)
                    res.raise_for_status()
                    return 1

                with ThreadPoolExecutor(max_workers=min(max_workers, len(to_upload))) as pool:
                    uploaded = sum(pool.map(_up_http, to_upload))

    stale_rels = [r for r in sorted(set(before.keys()) - current_rels) if not _should_skip_sync_rel(r)]
    if stale_rels:
        def _del(rel: str) -> int:
            try:
                delete_key(f"{prefix}{rel}")
                return 1
            except Exception:
                return 0

        with ThreadPoolExecutor(max_workers=min(max_workers, len(stale_rels))) as pool:
            deleted = sum(pool.map(_del, stale_rels))

    return {"uploaded": uploaded, "skipped": skipped, "deleted": deleted}


def upload_dir_tar_gz(
    r2_key: str,
    src_dir: str | Path,
    exclude_top_level: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Compress src_dir to a temporary .tar.gz and upload it to R2 (used for Matrix pre-bundle sharing)."""
    import tarfile
    import tempfile

    src = Path(src_dir)
    excl = {e.strip("/") for e in exclude_top_level if e.strip("/")}

    def _tar_filter(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if excl:
            norm = ti.name.lstrip("./")
            top = norm.split("/", 1)[0] if norm else ""
            if top in excl:
                return None
        return ti

    with tempfile.TemporaryDirectory(prefix="oneall_tar_") as td:
        tar_path = Path(td) / "archive.tar.gz"
        with tarfile.open(tar_path, "w:gz", compresslevel=3) as tf:
            tf.add(src, arcname=".", filter=_tar_filter if excl else None)
        return upload_file(r2_key, tar_path, content_type="application/gzip")


def download_dir_tar_gz(r2_key: str, dest_dir: str | Path) -> Path:
    """Download a .tar.gz from R2 and safely extract it into dest_dir."""
    import tarfile
    import tempfile

    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="oneall_untar_") as td:
        tar_path = Path(td) / "archive.tar.gz"
        download_file(r2_key, tar_path)
        with tarfile.open(tar_path, "r:gz") as tf:
            base = dest.resolve()
            for member in tf.getmembers():
                target = (base / member.name).resolve()
                if target != base and base not in target.parents:
                    raise ValueError(f"Tar entry escapes dest_dir: {member.name}")
            tf.extractall(path=base)
    return dest
