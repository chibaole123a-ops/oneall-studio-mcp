"""Sync OneAll Studio secrets to GitHub Actions & Worker .secrets.worker.json (zero secret echo)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL_SECRETS = ROOT / ".secrets.local.json"
WORKER_SECRETS = ROOT / ".secrets.worker.json"
DEFAULT_WORKER_BASE = "https://oneall-studio-mcp.chibaole123a.workers.dev"


def _set_gh_secret(name: str, value: str) -> None:
    proc = subprocess.run(
        ["gh", "secret", "set", name],
        input=value,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"gh secret set {name} failed: {(proc.stderr or proc.stdout).strip()[:240]}")


def main() -> int:
    if not LOCAL_SECRETS.exists() or not WORKER_SECRETS.exists():
        print("ERROR: Missing .secrets.local.json or .secrets.worker.json.", file=sys.stderr)
        return 1

    local = json.loads(LOCAL_SECRETS.read_text(encoding="utf-8"))
    worker = json.loads(WORKER_SECRETS.read_text(encoding="utf-8"))

    # 1. Read active gh CLI OAuth token into .secrets.worker.json (never printed)
    tok_proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=False)
    gh_token = (tok_proc.stdout or "").strip()
    if tok_proc.returncode != 0 or not gh_token:
        print("ERROR: Could not obtain gh auth token. Run `gh auth login`.", file=sys.stderr)
        return 1

    worker["GH_TOKEN"] = gh_token
    WORKER_SECRETS.write_text(json.dumps(worker, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Updated GH_TOKEN in .secrets.worker.json (gitignored, zero echo).")

    # 2. Push required secrets to GitHub Actions repository secrets (via stdin, zero echo)
    internal_secret = str(local.get("STUDIO_INTERNAL_SECRET") or worker.get("STUDIO_INTERNAL_SECRET") or "").strip()
    if not internal_secret:
        print("ERROR: STUDIO_INTERNAL_SECRET missing.", file=sys.stderr)
        return 1

    gh_secrets: dict[str, str] = {
        "STUDIO_INTERNAL_SECRET": internal_secret,
        "WORKER_BASE_URL": DEFAULT_WORKER_BASE,
    }
    opt = local.get("optional_modal_keys")
    if isinstance(opt, dict):
        for key in ("PEXELS_API_KEY", "PIXABAY_API_KEY", "FREESOUND_API_KEY"):
            val = str(opt.get(key) or "").strip()
            if val:
                gh_secrets[key] = val

    for name, val in gh_secrets.items():
        _set_gh_secret(name, val)
        print(f"  -> GitHub Actions secret `{name}` set.")

    print(f"Done: synced {len(gh_secrets)} GitHub Actions secret(s) + Worker GH_TOKEN.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
