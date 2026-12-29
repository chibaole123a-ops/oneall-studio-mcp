"""Sync local studio_seed/ to Cloudflare R2 `brain/` prefix ($0, stdlib urllib via /internal/r2/*)."""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from modal_studio.r2_storage import _guess_content_type


def main() -> int:
    secrets_path = ROOT / ".secrets.local.json"
    if not secrets_path.exists():
        print("ERROR: .secrets.local.json not found.", file=sys.stderr)
        return 1
    secrets = json.loads(secrets_path.read_text(encoding="utf-8"))
    internal_secret = str(secrets.get("STUDIO_INTERNAL_SECRET") or "").strip()
    if not internal_secret:
        print("ERROR: STUDIO_INTERNAL_SECRET missing.", file=sys.stderr)
        return 1

    base = os.environ.get("WORKER_BASE_URL", "https://oneall-studio-mcp.chibaole123a.workers.dev").rstrip("/")
    seed_root = ROOT / "studio_seed"
    if not seed_root.exists():
        print("ERROR: studio_seed/ directory not found.", file=sys.stderr)
        return 1

    uploaded = 0
    local_keys: set[str] = set()
    for fp in sorted(seed_root.rglob("*")):
        if not fp.is_file():
            continue
        rel = fp.relative_to(seed_root).as_posix()
        r2_key = f"brain/{rel}"
        local_keys.add(r2_key)
        encoded = "/".join(urllib.parse.quote(seg, safe="") for seg in r2_key.split("/"))
        url = f"{base}/internal/r2/{encoded}"
        data = fp.read_bytes()
        req = urllib.request.Request(
            url,
            data=data,
            method="PUT",
            headers={
                "X-Studio-Internal-Secret": internal_secret,
                "Content-Type": _guess_content_type(fp),
                "User-Agent": "OneAllStudio-Sync/1.0",
            },
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"Upload failed ({resp.status}) for {r2_key}")
        uploaded += 1
        print(f"  -> {r2_key} ({len(data)} bytes)")

    # Prune stale keys under brain/skills/ that no longer exist locally
    list_url = f"{base}/internal/r2-list?prefix={urllib.parse.quote('brain/skills/', safe='')}"
    list_req = urllib.request.Request(
        list_url,
        method="GET",
        headers={"X-Studio-Internal-Secret": internal_secret, "User-Agent": "OneAllStudio-Sync/1.0"},
    )
    pruned = 0
    with urllib.request.urlopen(list_req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
        for obj in payload.get("objects") or []:
            key = str(obj.get("key") or "")
            if key and key not in local_keys:
                encoded = "/".join(urllib.parse.quote(seg, safe="") for seg in key.split("/"))
                del_req = urllib.request.Request(
                    f"{base}/internal/r2/{encoded}",
                    method="DELETE",
                    headers={"X-Studio-Internal-Secret": internal_secret, "User-Agent": "OneAllStudio-Sync/1.0"},
                )
                with urllib.request.urlopen(del_req, timeout=30):
                    pass
                pruned += 1
                print(f"  [pruned] {key}")

    print(f"Synced {uploaded} brain file(s) to R2 `brain/` (pruned {pruned} stale skill file(s)).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
