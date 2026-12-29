"""Shared SSRF URL validation and sanitized subprocess environment helpers."""

from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlparse

MAX_INGEST_DOWNLOAD_BYTES = 250 * 1024 * 1024  # 250 MiB safety cap for remote URL downloads

_SAFE_EXEC_ENV_KEYS = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "TEMP",
    "TMP",
    "TZ",
    "PYTHONPATH",
    "NODE_PATH",
    "UV_CACHE_DIR",
    "PIP_CACHE_DIR",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "FONTCONFIG_PATH",
    "NVIDIA_VISIBLE_DEVICES",
    "CUDA_VISIBLE_DEVICES",
)

_SENSITIVE_KEY_MARKERS = (
    "SECRET",
    "TOKEN",
    "API_KEY",
    "ACCESS_KEY",
    "PASSPHRASE",
    "PASSWORD",
    "CREDENTIAL",
    "PRIVATE_KEY",
)


def _is_non_public_ip(ip_str: str) -> bool:
    ip_obj = ipaddress.ip_address(ip_str)
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def is_safe_public_http_url(raw_url: str, *, resolve_dns: bool = True) -> tuple[bool, str]:
    """Validate public http/https URL and block localhost/private/link-local IPs (SSRF protection)."""
    url_str = str(raw_url or "").strip()
    if not url_str:
        return False, "URL is empty."
    if url_str.startswith("-"):
        return False, "Blocked URL starting with '-'."
    parsed = urlparse(url_str)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False, "URL must use http:// or https:// with a valid hostname."
    host = parsed.hostname.strip().lower().rstrip(".")
    if (
        not host
        or host in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "metadata.google.internal")
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".localhost")
    ):
        return False, f"Blocked non-public host: {host}"

    # Direct IP literal check before DNS lookup
    try:
        if _is_non_public_ip(host):
            return False, f"Blocked non-public IP literal: {host}"
        return True, ""
    except ValueError:
        pass

    if not resolve_dns:
        return True, ""

    try:
        infos = socket.getaddrinfo(
            host,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            proto=socket.IPPROTO_TCP,
        )
    except Exception as exc:
        return False, f"DNS resolution failed for {host}: {exc}"
    if not infos:
        return False, f"DNS returned no addresses for {host}"
    for _fam, _type, _proto, _canon, sockaddr in infos:
        ip_str = sockaddr[0]
        try:
            if _is_non_public_ip(ip_str):
                return False, f"Blocked non-public IP {ip_str} for host {host}"
        except ValueError:
            continue
    return True, ""


def validate_public_http_url(raw_url: str, *, resolve_dns: bool = True) -> str:
    """Validate a public http/https URL or raise ValueError."""
    ok, err = is_safe_public_http_url(raw_url, resolve_dns=resolve_dns)
    if not ok:
        raise ValueError(err)
    return str(raw_url).strip()


def build_sanitized_exec_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build an allowlisted subprocess environment that never leaks Modal/R2/API secrets."""
    clean: dict[str, str] = {}
    for key in _SAFE_EXEC_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            clean[key] = val
    if extra:
        for k, v in extra.items():
            upper = k.upper()
            if any(m in upper for m in _SENSITIVE_KEY_MARKERS):
                continue
            clean[k] = v
    return clean
