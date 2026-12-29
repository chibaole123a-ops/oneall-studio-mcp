"""Free-first media aggregator, watermark filtering, Visual Candidate Grid, and Openverse/Freesound router."""

from __future__ import annotations

import base64
import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_PROVIDERS: dict[str, Any] = {
    "mode": "free_only",
    "stock_video": ["archive_org", "wikimedia", "nasa", "dvids_optional", "pexels_optional", "pixabay_optional"],
    "stock_image": [
        "wikimedia",
        "openverse",
        "nasa",
        "pexels_optional",
        "pixabay_optional",
        "local_cc0",
    ],
    "vector_svg": ["openverse_svg", "wikimedia_svg"],
    "sfx": ["freesound_optional", "openverse", "wikimedia_audio", "local_sfx"],
    "music": ["openverse_jamendo", "freesound_optional", "jamendo_optional", "local_cc0"],
    "model_3d": ["smithsonian", "nasa_3d", "polyhaven", "poly_pizza_optional", "sketchfab_optional"],
    "paid_adapters": [],
}

WIKIMEDIA_USER_AGENT = (
    "OneAllStudioMCP/9.0 (https://github.com/chibaole123a-ops/oneall-studio-mcp) httpx"
)
_STOPWORDS = {"the", "of", "in", "on", "at", "for", "and", "with", "a", "an", "to", "from"}
DRONE_HORROR_TAGS = {
    "drone",
    "horror",
    "creepy",
    "haunted",
    "scary",
    "eerie",
    "spooky",
    "noise",
    "hum",
    "wind",
    "rain",
    "thunder",
    "sfx",
    "terror",
    "nightmare",
}
RHYTHMIC_MUSIC_TAGS = {
    "beat",
    "beats",
    "percussion",
    "drums",
    "drummachine",
    "groove",
    "pulse",
    "rhythmic",
    "piano",
    "orchestra",
    "synthesizer",
    "electronic",
    "cinematic",
    "upbeat",
    "speed_medium",
    "speed_high",
}
_DARK_AMBIENT_HINTS = ("horror", "drone", "scary", "creepy", "haunted", "eerie", "spooky", "soundscape", "terror")

MOOD_CONFLICT_MAP: dict[str, tuple[set[str], set[str], set[str]]] = {
    "urgent": (
        {"urgent", "tense", "tension", "thriller", "investigative", "crisis", "action", "tech", "electronic", "driving", "epic", "energetic", "upbeat", "fast", "pulse", "cyber", "modern", "corporate", "documentary", "science", "engineering"},
        {"melancholic", "melancholy", "sad", "sadness", "funeral", "lullaby", "sleep", "meditation", "crying", "grief", "depressing", "romantic", "ballad", "wedding", "christmas", "xmas"},
        {"darkest", "funeral", "lullaby", "sad"},
    ),
    "calm": (
        {"sad", "melancholic", "emotional", "calm", "peaceful", "piano", "reflective", "nostalgic", "poetic", "gentle", "soft", "ambient", "lullaby"},
        {"dubstep", "edm", "club", "party", "metal", "hardcore", "punk", "trap", "rave", "aggressive", "speed_high"},
        set(),
    ),
    "bright": (
        {"happy", "cheerful", "fun", "playful", "sunny", "bright", "uplifting", "inspirational", "travel", "lifestyle"},
        {"sad", "melancholic", "dark", "darkness", "gloomy", "grief", "tragic", "depressing", "aggressive", "doom", "apocalypse", "funeral"},
        {"darkest", "funeral", "doom"},
    ),
}


def music_mood_penalty(query: str, tags: list[str], title: str = "") -> tuple[bool, int]:
    """Return (exclude, ranking_bonus) rejecting emotional mood clashes against the search query."""
    q_tokens = {tok.strip(".,!?;:\"'()").lower() for tok in str(query or "").split() if tok.strip()}
    tag_set = {str(t).lower().strip() for t in (tags or []) if t}
    title_low = str(title or "").lower()

    urgent_q, sad_tags, sad_title = MOOD_CONFLICT_MAP["urgent"]
    calm_q, hyper_tags, _ = MOOD_CONFLICT_MAP["calm"]
    bright_q, dark_tags, dark_title = MOOD_CONFLICT_MAP["bright"]

    hits_urgent = bool(q_tokens & urgent_q)
    hits_calm = bool(q_tokens & calm_q)
    hits_bright = bool(q_tokens & bright_q)

    if hits_urgent and not hits_calm:
        if (tag_set & sad_tags) or any(tok in title_low for tok in sad_title):
            return True, -10
    if hits_calm and not hits_urgent:
        if tag_set & hyper_tags:
            return True, -10
    if hits_bright and not (tag_set and (q_tokens & dark_tags)):
        if (tag_set & dark_tags) or any(tok in title_low for tok in dark_title):
            return True, -10

    bonus = sum(1 for t in tag_set if t in RHYTHMIC_MUSIC_TAGS)
    return False, bonus


def _query_wants_dark_ambient(query: str) -> bool:
    """Return True only when the user/AI explicitly asks for dark horror/drone textures."""
    q = str(query or "").lower()
    return any(tok in q for tok in _DARK_AMBIENT_HINTS)


def _relax_query_two_words(query: str) -> str | None:
    """Return a concise 2-word fallback query when 3+ word queries return zero hits."""
    tokens = [t.strip() for t in str(query or "").split() if t.strip()]
    meaningful = [t for t in tokens if t.lower() not in _STOPWORDS]
    pool = meaningful if len(meaningful) >= 2 else tokens
    if len(pool) <= 2:
        return None
    relaxed = " ".join(pool[:2])
    return relaxed if relaxed.lower() != str(query or "").strip().lower() else None


def compute_sea_route(
    origin: list[float] | tuple[float, float],
    destination: list[float] | tuple[float, float],
    restrictions: list[str] | None = None,
    units: str = "km",
    out_geojson_path: Path | None = None,
) -> dict[str, Any]:
    """Compute a land-avoiding maritime shipping route GeoJSON Feature via searoute."""
    if len(origin) != 2 or len(destination) != 2:
        raise ValueError("origin and destination must be [lon, lat] 2-element arrays.")
    orig = [float(origin[0]), float(origin[1])]
    dest = [float(destination[0]), float(destination[1])]
    if not (-180.0 <= orig[0] <= 180.0 and -90.0 <= orig[1] <= 90.0):
        raise ValueError(f"Invalid origin [lon, lat]: {orig}")
    if not (-180.0 <= dest[0] <= 180.0 and -90.0 <= dest[1] <= 90.0):
        raise ValueError(f"Invalid destination [lon, lat]: {dest}")
    unit_key = units if units in ("km", "naut", "mi") else "km"
    restr = list(restrictions) if restrictions is not None else ["northwest"]

    import searoute as sr

    feature = sr.searoute(orig, dest, units=unit_key, restrictions=restr, append_orig_dest=True)
    coords = list(feature.get("geometry", {}).get("coordinates") or [])
    props = dict(feature.get("properties") or {})
    lons = [float(c[0]) for c in coords] if coords else [orig[0], dest[0]]
    lats = [float(c[1]) for c in coords] if coords else [orig[1], dest[1]]
    bbox = [round(min(lons), 4), round(min(lats), 4), round(max(lons), 4), round(max(lats), 4)]
    passes_arctic = bool(lats and max(lats) > 66.5)
    saved_path: str | None = None
    if out_geojson_path is not None:
        out_geojson_path.parent.mkdir(parents=True, exist_ok=True)
        out_geojson_path.write_text(json.dumps(feature, ensure_ascii=False, indent=2), encoding="utf-8")
        saved_path = str(out_geojson_path)
    out: dict[str, Any] = {
        "ok": True,
        "distance": round(float(props.get("length", 0.0)), 2),
        "units": str(props.get("units", unit_key)),
        "point_count": len(coords),
        "restrictions": restr,
        "bbox": bbox,
        "passes_arctic": passes_arctic,
        "geojson_path": saved_path,
        "sample_coords": coords[:4] + (coords[-2:] if len(coords) > 4 else []),
    }
    if passes_arctic:
        out["routing_note"] = (
            "Route passes via Arctic/Northern Sea Route. Add 'northwest' and 'bering' "
            "to restrictions for Cape of Good Hope / southern ocean routing."
        )
    return out


def search_dvids_videos(query: str, count: int = 5) -> list[dict[str, Any]]:
    """Optional DVIDS public-domain HD video search (activates when DVIDS_API_KEY is set)."""
    api_key = os.environ.get("DVIDS_API_KEY")
    if not api_key or not query:
        return []
    import httpx

    resp = httpx.get(
        "https://api.dvidshub.net/search",
        params={"api_key": api_key, "q": query, "type": "video", "max_results": min(count, 10)},
        headers={"User-Agent": WIKIMEDIA_USER_AGENT},
        timeout=15.0,
    )
    resp.raise_for_status()
    items: list[dict[str, Any]] = []
    for r in (resp.json().get("results") or [])[:count]:
        dl = r.get("download_url") or r.get("hls_url") or r.get("url")
        if not dl:
            continue
        items.append(
            {
                "id": r.get("id"),
                "title": trim_text(r.get("title"), 90),
                "published_at": str(r.get("date") or "")[:10],
                "download_url": dl,
                "preview_url": r.get("thumbnail"),
                "source_url": r.get("url"),
                "duration": r.get("duration"),
                "quality_tier": "hd",
                "source": "dvids",
                "attribution": "DVIDS (Public Domain)",
            }
        )
    return items

WATERMARK_DOMAINS = (
    "shutterstock",
    "gettyimages",
    "istockphoto",
    "istockimg",
    "alamy",
    "dreamstime",
    "123rf",
    "depositphotos",
    "vecteezy",
    "bigstockphoto",
    "ftcdn.net",
    "stock.adobe.com",
    "slideserve.com",
    "lookaside.fbsbx.com",
    "stockcake.com",
)

def _is_low_quality_stock_url(url: str | None) -> bool:
    if not url:
        return False
    low = str(url).lower()
    return ("freepik.com/premium" in low) or ("img.freepik.com/premium-photo" in low)

VOCAL_TAGS = {"vocal", "vocals", "singing", "singer", "speech", "spoken", "acapella", "rap", "lyrics"}
MIN_IMAGE_WIDTH = 800
MIN_ARCHIVAL_IMAGE_WIDTH = 320


def rank_image_candidates(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Tag images hd vs archival_sd and rank HD first without dropping historical archival media."""
    ranked: list[dict[str, Any]] = []
    for it in items:
        w = int(it.get("width") or 0)
        tier = it.get("quality_tier") or ("hd" if (not w or w >= MIN_IMAGE_WIDTH) else "archival_sd")
        ranked.append({**it, "quality_tier": tier})
    ranked.sort(
        key=lambda x: (
            0 if x.get("quality_tier") == "hd" else 1,
            -int(x.get("width") or 0),
        )
    )
    return ranked[:limit]


def is_watermarked_url(url: str | None) -> bool:
    """Return True if URL belongs to a known watermarked stock agency or scraper-blocked domain."""
    if not url:
        return False
    host = urlparse(str(url)).netloc.lower()
    full = str(url).lower()
    return _is_low_quality_stock_url(url) or any(dom in host or f"{dom}." in full for dom in WATERMARK_DOMAINS)


def trim_text(value: Any, max_len: int = 140) -> str:
    txt = " ".join(str(value or "").split())
    return txt if len(txt) <= max_len else f"{txt[: max_len - 1].rstrip()}…"


def load_providers_config(brain_root: Path) -> dict[str, Any]:
    path = brain_root / "providers.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return DEFAULT_PROVIDERS


def _compress_jpeg_b64(img: Any, max_bytes: int = 245_000) -> tuple[bytes, str]:
    for q in (82, 70, 58, 46, 36):
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=q, optimize=True)
        raw = buf.getvalue()
        if len(raw) <= max_bytes:
            return raw, base64.b64encode(raw).decode("ascii")
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=28, optimize=True)
    raw = buf.getvalue()
    return raw, base64.b64encode(raw).decode("ascii")


def _fetch_thumb_bytes(url: str) -> bytes | None:
    import httpx

    try:
        r = httpx.get(
            url,
            headers={"User-Agent": WIKIMEDIA_USER_AGENT},
            follow_redirects=True,
            timeout=6.0,
        )
        if r.status_code == 200 and r.content and len(r.content) < 6_000_000:
            return r.content
    except Exception:
        return None
    return None


def build_candidates_grid(
    items: list[dict[str, Any]], out_jpg: Path, max_bytes: int = 245_000
) -> tuple[Path, str] | None:
    """Build a numbered <=245KB JPEG contact grid (#1..#8) for visual AI candidate selection."""
    from PIL import Image, ImageDraw

    candidates = [it for it in items if isinstance(it, dict)][:8]
    if not candidates:
        return None

    # Gather thumbnail URLs; use Pexels 3-beat video_pictures strip when present.
    fetch_jobs: list[tuple[int, int, str]] = []
    for idx, it in enumerate(candidates):
        vp = it.get("video_pictures")
        if isinstance(vp, list) and len(vp) >= 3:
            picks = [vp[0], vp[len(vp) // 2], vp[-1]]
            for s_idx, u in enumerate(picks):
                if isinstance(u, str) and u.startswith("http"):
                    fetch_jobs.append((idx, s_idx, u))
        else:
            thumb = it.get("preview_url") or it.get("thumbnail") or it.get("download_url") or it.get("url")
            thumb_low = str(thumb or "").lower().split("?")[0]
            if (
                isinstance(thumb, str)
                and thumb.startswith("http")
                and not thumb_low.endswith((".glb", ".gltf", ".bin", ".svg", ".mp4", ".webm", ".ogv", ".mp3", ".wav", ".ogg"))
            ):
                fetch_jobs.append((idx, 0, thumb))

    fetched: dict[tuple[int, int], bytes] = {}
    if fetch_jobs:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {pool.submit(_fetch_thumb_bytes, url): (i, s) for i, s, url in fetch_jobs}
            for fut, key in futs.items():
                raw = fut.result()
                if raw:
                    fetched[key] = raw

    has_any_image = bool(fetched)
    if not has_any_image:
        return None

    tile_w, tile_h = 320, 220
    cols = 2 if len(candidates) <= 4 else 4
    rows = (len(candidates) + cols - 1) // cols
    gap = 8
    canvas = Image.new(
        "RGB",
        (cols * tile_w + (cols + 1) * gap, rows * tile_h + (rows + 1) * gap),
        (14, 18, 28),
    )

    for idx, it in enumerate(candidates):
        col, row = idx % cols, idx // cols
        x0 = gap + col * (tile_w + gap)
        y0 = gap + row * (tile_h + gap)
        tile = Image.new("RGB", (tile_w, tile_h), (24, 30, 44))
        vp = [fetched[(idx, s)] for s in (0, 1, 2) if (idx, s) in fetched]
        if len(vp) >= 2:
            strip_w = tile_w // len(vp)
            for s_i, raw in enumerate(vp):
                try:
                    sub = Image.open(io.BytesIO(raw)).convert("RGB")
                    sub = sub.resize((strip_w, tile_h - 32))
                    tile.paste(sub, (s_i * strip_w, 0))
                except Exception:
                    pass
        elif (idx, 0) in fetched:
            try:
                sub = Image.open(io.BytesIO(fetched[(idx, 0)])).convert("RGB")
                sub.thumbnail((tile_w, tile_h - 32))
                tile.paste(sub, ((tile_w - sub.width) // 2, (tile_h - 32 - sub.height) // 2))
            except Exception:
                pass

        draw = ImageDraw.Draw(tile)
        draw.rectangle([0, 0, 44, 28], fill=(15, 23, 42))
        draw.text((8, 7), f"#{idx + 1}", fill=(250, 204, 21))
        meta_parts = []
        w_val, h_val = it.get("width"), it.get("height")
        if w_val and h_val:
            meta_parts.append(f"{w_val}x{h_val}")
        dur_val = it.get("duration")
        if dur_val:
            meta_parts.append(f"{float(dur_val):.1f}s")
        src_val = it.get("source") or it.get("provider") or ""
        if src_val:
            meta_parts.append(str(src_val)[:14])
        draw.rectangle([0, tile_h - 30, tile_w, tile_h], fill=(10, 14, 24))
        draw.text((8, tile_h - 22), " | ".join(meta_parts) or f"Candidate {idx + 1}", fill=(226, 232, 240))
        canvas.paste(tile, (x0, y0))

    raw_jpg, b64 = _compress_jpeg_b64(canvas, max_bytes=max_bytes)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw_jpg)
    return out_jpg, b64


def _pick_pexels_video_file(video_files: list[dict[str, Any]]) -> dict[str, Any] | None:
    mp4s = [f for f in video_files if f.get("file_type") == "video/mp4" and f.get("link")]
    if not mp4s:
        mp4s = [f for f in video_files if f.get("link")]
    if not mp4s:
        return None

    def _short_edge(f: dict[str, Any]) -> int:
        w = int(f.get("width") or 0)
        h = int(f.get("height") or 0)
        if w > 0 and h > 0:
            return min(w, h)
        return max(w, h)

    hd = [f for f in mp4s if _short_edge(f) >= 720]
    pool = hd if hd else mp4s
    return min(
        pool,
        key=lambda f: (
            abs(_short_edge(f) - 1080),
            -max(int(f.get("width") or 0), int(f.get("height") or 0)),
            -int(f.get("width") or 0),
        ),
    )


def _pick_pixabay_video(videos_dict: dict[str, Any]) -> dict[str, Any] | None:
    for tier in ("large", "medium", "small", "tiny"):
        entry = videos_dict.get(tier)
        if isinstance(entry, dict) and entry.get("url"):
            return entry
    return None


def _resolve_nasa_download_url(collection_href: str | None, media_type: str) -> str | None:
    if not collection_href:
        return None
    import httpx

    try:
        r = httpx.get(collection_href, headers={"User-Agent": WIKIMEDIA_USER_AGENT}, timeout=8.0)
        r.raise_for_status()
        urls = [str(u) for u in (r.json() or []) if isinstance(u, str)]
    except Exception:
        return None
    if media_type == "video":
        mp4s = [u for u in urls if u.lower().endswith(".mp4")]
        if not mp4s:
            return None
        preferred = [u for u in mp4s if "~medium" in u or "~large" in u or "~orig" in u]
        return preferred[0] if preferred else mp4s[0]
    imgs = [u for u in urls if u.lower().endswith((".jpg", ".jpeg", ".png"))]
    if not imgs:
        return None
    for marker in ("~large", "~orig", "~medium"):
        hit = next((u for u in imgs if marker in u), None)
        if hit:
            return hit
    return imgs[0]


def parse_nasa_items(payload: dict[str, Any], count: int = 3) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for entry in (payload.get("collection", {}).get("items") or [])[:count]:
        data = (entry.get("data") or [{}])[0]
        links = entry.get("links") or []
        thumb = links[0].get("href") if links else None
        items.append(
            {
                "nasa_id": data.get("nasa_id"),
                "title": trim_text(data.get("title"), 90),
                "media_type": data.get("media_type"),
                "source": "nasa",
                "preview_url": thumb,
                "collection_href": entry.get("href"),
                "download_url": None,
                "attribution": f"NASA ({data.get('nasa_id')})",
            }
        )
    return items


def search_jamendo_music(
    query: str, count: int = 5, instrumental_only: bool = True
) -> list[dict[str, Any]]:
    """Optional Jamendo direct API music search (activates when JAMENDO_CLIENT_ID is set)."""
    client_id = os.environ.get("JAMENDO_CLIENT_ID")
    if not client_id or not query:
        return []
    import httpx

    params: dict[str, Any] = {
        "client_id": client_id,
        "format": "json",
        "limit": min(max(count * 2, 5), 20),
        "search": query,
        "include": "musicinfo",
        "order": "popularity_total",
    }
    if instrumental_only:
        params["vocalinstrumental"] = "instrumental"
    resp = httpx.get(
        "https://api.jamendo.com/v3.0/tracks/",
        params=params,
        headers={"User-Agent": WIKIMEDIA_USER_AGENT},
        timeout=15.0,
    )
    resp.raise_for_status()
    items: list[dict[str, Any]] = []
    for r in resp.json().get("results") or []:
        url = r.get("audiodownload") or r.get("audio")
        if not url:
            continue
        dur_s = round(float(r.get("duration") or 0.0), 2)
        if dur_s > 0 and dur_s < 20.0:
            continue
        minfo = r.get("musicinfo") or {}
        tags_raw = (minfo.get("tags") or {}).get("genres") or []
        moods_raw = (minfo.get("tags") or {}).get("vartags") or []
        tags = [str(t).lower() for t in (list(tags_raw) + list(moods_raw))][:10]
        title_str = trim_text(r.get("name"), 80)
        if not _query_wants_dark_ambient(query) and any(t in DRONE_HORROR_TAGS for t in tags):
            continue
        mood_excl, mood_bonus = music_mood_penalty(query, tags, title_str)
        if mood_excl:
            continue
        items.append(
            {
                "id": r.get("id"),
                "title": title_str,
                "duration": dur_s,
                "download_url": url,
                "preview_url": r.get("audio") or url,
                "source_url": r.get("shareurl"),
                "tags": tags,
                "description": trim_text(f"{r.get('artist_name') or 'Jamendo'} — {minfo.get('speed') or ''}", 140),
                "license": str(r.get("license_ccurl") or "cc-by"),
                "source": "jamendo",
                "_rank": mood_bonus,
            }
        )
    items.sort(key=lambda x: x.get("_rank", 0), reverse=True)
    for it in items:
        it.pop("_rank", None)
    return items[:count]


def search_openverse_audio(
    query: str, kind: str, count: int = 5, instrumental_only: bool = True
) -> list[dict[str, Any]]:
    import httpx

    wants_dark = _query_wants_dark_ambient(query)
    category = "music" if kind == "music" else "sound_effect"

    def _run_ov(q_text: str, *, license_type: str | None = "commercial", source: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "q": q_text,
            "category": category,
            "page_size": min(max(count * 3, 10), 20),
        }
        if license_type:
            params["license_type"] = license_type
        if source:
            params["source"] = source
        resp = httpx.get(
            "https://api.openverse.org/v1/audio/",
            params=params,
            headers={"User-Agent": WIKIMEDIA_USER_AGENT},
            timeout=15.0,
        )
        resp.raise_for_status()
        out: list[dict[str, Any]] = []
        for r in resp.json().get("results") or []:
            url = r.get("url")
            if not url:
                continue
            dur_s = round(float(r.get("duration") or 0.0) / 1000.0, 2)
            if kind == "music" and dur_s > 0 and dur_s < 20.0:
                continue
            if kind == "sfx" and dur_s > 12.0:
                continue
            tags = [str(t.get("name") or t).lower() for t in (r.get("tags") or []) if t][:12]
            title_str = trim_text(r.get("title"), 80)
            if kind == "music" and instrumental_only and any(t in VOCAL_TAGS for t in tags):
                continue
            if kind == "music" and not wants_dark and any(t in DRONE_HORROR_TAGS for t in tags):
                continue
            rhythm_score = sum(1 for t in tags if t in RHYTHMIC_MUSIC_TAGS)
            if kind == "music":
                mood_excl, mood_bonus = music_mood_penalty(query, tags, title_str)
                if mood_excl:
                    continue
                rhythm_score = mood_bonus
            src_name = str(r.get("source") or "openverse")
            out.append(
                {
                    "id": r.get("id"),
                    "title": title_str,
                    "duration": dur_s,
                    "download_url": url,
                    "preview_url": r.get("audio_url") or url,
                    "source_url": r.get("foreign_landing_url"),
                    "tags": tags,
                    "description": trim_text(r.get("attribution"), 140),
                    "license": f"{r.get('license', '')} {r.get('license_version', '')}".strip(),
                    "source": src_name,
                    "_rank": (1 if src_name == "jamendo" else 0, rhythm_score, 1 if dur_s >= 45 else 0),
                }
            )
        out.sort(key=lambda x: x["_rank"], reverse=True)
        for it in out:
            it.pop("_rank", None)
        return out

    items = _run_ov(query, license_type="commercial")
    if len(items) < min(2, count):
        relaxed = _relax_query_two_words(query)
        if relaxed:
            extra = _run_ov(relaxed, license_type="commercial")
            seen = {i.get("download_url") for i in items}
            items.extend([x for x in extra if x.get("download_url") not in seen])
    if kind == "music" and len(items) < min(2, count):
        # Broaden to all CC Jamendo music tracks (exact license metadata preserved).
        extra_j = _run_ov(query, license_type=None, source="jamendo")
        if not extra_j:
            relaxed = _relax_query_two_words(query)
            if relaxed:
                extra_j = _run_ov(relaxed, license_type=None, source="jamendo")
        seen = {i.get("download_url") for i in items}
        items.extend([x for x in extra_j if x.get("download_url") not in seen])
    return items[:count]


def search_nasa_media(query: str, media_type: str = "image", count: int = 6) -> list[dict[str, Any]]:
    """Search NASA Images/Video Library with automatic 2-word query relaxation when long queries miss."""
    import httpx

    def _run(q_text: str) -> list[dict[str, Any]]:
        resp = httpx.get(
            "https://images-api.nasa.gov/search",
            params={"q": q_text, "media_type": media_type},
            headers={"User-Agent": WIKIMEDIA_USER_AGENT},
            timeout=12.0,
        )
        resp.raise_for_status()
        parsed = parse_nasa_items(resp.json(), count=count)
        out_list: list[dict[str, Any]] = []
        for it in parsed:
            du = _resolve_nasa_download_url(it.get("collection_href"), media_type)
            if du:
                it["download_url"] = du
                it.setdefault("quality_tier", "hd")
                it.setdefault("tier", 1)
                out_list.append(it)
        return out_list

    items = _run(query)
    if len(items) < min(2, count):
        relaxed = _relax_query_two_words(query)
        if relaxed and relaxed.lower() != query.strip().lower():
            extra = _run(relaxed)
            seen = {i.get("download_url") for i in items}
            for x in extra:
                if x.get("download_url") not in seen:
                    x["relaxed_query"] = relaxed
                    items.append(x)
    return items[:count]


def search_openverse_images(query: str, count: int = 8) -> list[dict[str, Any]]:
    import httpx

    def _run(q_text: str) -> list[dict[str, Any]]:
        resp = httpx.get(
            "https://api.openverse.org/v1/images/",
            params={"q": q_text, "page_size": min(max(count * 2, 8), 24), "license_type": "commercial"},
            headers={"User-Agent": WIKIMEDIA_USER_AGENT},
            timeout=15.0,
        )
        resp.raise_for_status()
        out_items: list[dict[str, Any]] = []
        for r in resp.json().get("results") or []:
            url = r.get("url")
            if not url or is_watermarked_url(url) or is_watermarked_url(r.get("foreign_landing_url")):
                continue
            w = int(r.get("width") or 0)
            h = int(r.get("height") or 0)
            if w and w < MIN_ARCHIVAL_IMAGE_WIDTH:
                continue
            out_items.append(
                {
                    "title": trim_text(r.get("title"), 90),
                    "download_url": url,
                    "preview_url": r.get("thumbnail") or url,
                    "source_url": r.get("foreign_landing_url"),
                    "width": w or None,
                    "height": h or None,
                    "quality_tier": "hd" if (not w or w >= MIN_IMAGE_WIDTH) else "archival_sd",
                    "source": r.get("source") or "openverse",
                    "license": f"{r.get('license', '')} {r.get('license_version', '')}".strip(),
                    "attribution": trim_text(r.get("attribution"), 120),
                    "tier": 1,
                }
            )
        return out_items

    items = _run(query)
    if len(items) < min(2, count):
        relaxed = _relax_query_two_words(query)
        if relaxed and relaxed.lower() != query.strip().lower():
            extra = _run(relaxed)
            seen = {i.get("download_url") for i in items}
            for x in extra:
                if x.get("download_url") not in seen:
                    x["relaxed_query"] = relaxed
                    items.append(x)
    return rank_image_candidates(items, count)


def search_openverse_svgs(query: str, count: int = 6) -> list[dict[str, Any]]:
    import httpx

    def _run(q_text: str) -> list[dict[str, Any]]:
        resp = httpx.get(
            "https://api.openverse.org/v1/images/",
            params={"q": q_text, "extension": "svg", "page_size": min(max(count * 2, 6), 20)},
            headers={"User-Agent": WIKIMEDIA_USER_AGENT},
            timeout=15.0,
        )
        resp.raise_for_status()
        out: list[dict[str, Any]] = []
        for r in resp.json().get("results") or []:
            url = r.get("url")
            if not url or is_watermarked_url(url) or is_watermarked_url(r.get("foreign_landing_url")):
                continue
            src_slug = str(r.get("source") or "svg").lower()
            out.append(
                {
                    "title": trim_text(r.get("title"), 90),
                    "download_url": url,
                    "preview_url": r.get("thumbnail"),
                    "source_url": r.get("foreign_landing_url"),
                    "width": int(r.get("width") or 0) or None,
                    "height": int(r.get("height") or 0) or None,
                    "mime": "image/svg+xml",
                    "quality_tier": "vector_svg",
                    "source": f"openverse_{src_slug}",
                    "license": f"{r.get('license', '')} {r.get('license_version', '')}".strip(),
                    "attribution": trim_text(r.get("attribution"), 120),
                }
            )
        return out

    items = _run(query)
    if len(items) < min(2, count):
        relaxed = _relax_query_two_words(query)
        if relaxed:
            extra = _run(relaxed)
            seen = {i.get("download_url") for i in items}
            items.extend([x for x in extra if x.get("download_url") not in seen])
    return items[:count]


def search_wikimedia_media(query: str, media_type: str = "image", count: int = 6) -> list[dict[str, Any]]:
    import httpx

    def _query_once(q_text: str) -> list[dict[str, Any]]:
        import time as _time

        if media_type == "video":
            gsrsearch = f"{q_text} filetype:video"
            thumb_w = "480"
        elif media_type == "audio":
            gsrsearch = f"{q_text} filetype:audio"
            thumb_w = "480"
        elif media_type == "svg":
            gsrsearch = f"{q_text} filetype:drawing"
            thumb_w = "640"
        else:
            gsrsearch = q_text
            thumb_w = "480"
        data: dict[str, Any] = {}
        for attempt in range(2):
            resp = httpx.get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": gsrsearch,
                    "gsrnamespace": "6",
                    "gsrlimit": str(min(max(count * 2, 8), 20)),
                    "prop": "imageinfo",
                    "iiprop": "url|mime|size|extmetadata",
                    "iiurlwidth": thumb_w,
                    "format": "json",
                },
                headers={"User-Agent": WIKIMEDIA_USER_AGENT},
                timeout=15.0,
            )
            resp.raise_for_status()
            data = resp.json()
            err_code = str((data.get("error") or {}).get("code") or "")
            if err_code == "cirrussearch-too-busy-error" and attempt == 0:
                _time.sleep(0.8)
                continue
            break
        pages = data.get("query", {}).get("pages", {})
        found: list[dict[str, Any]] = []
        for p in pages.values():
            info = (p.get("imageinfo") or [{}])[0]
            url = info.get("url")
            mime = str(info.get("mime") or "")
            if not url or is_watermarked_url(url):
                continue
            if media_type == "image":
                if not mime.startswith("image/") or mime == "image/svg+xml":
                    continue
                w = int(info.get("width") or 0)
                if w and w < MIN_ARCHIVAL_IMAGE_WIDTH:
                    continue
                tier = "hd" if (not w or w >= MIN_IMAGE_WIDTH) else "archival_sd"
            elif media_type == "svg":
                if mime != "image/svg+xml":
                    continue
                sz = int(info.get("size") or 0)
                if sz > 2_500_000:
                    continue
                tier = "vector_svg"
            elif media_type == "audio":
                if not (
                    mime.startswith("audio/")
                    or mime == "application/ogg"
                    or url.lower().endswith((".ogg", ".oga", ".mp3", ".wav", ".flac"))
                ):
                    continue
                sz = int(info.get("size") or 0)
                if sz > 5_000_000:
                    continue
                tier = "audio"
            else:
                if not (mime.startswith("video/") or url.lower().endswith((".mp4", ".webm", ".ogv"))):
                    continue
                tier = "hd" if int(info.get("height") or 0) >= 720 else "archival_sd"
            ext = info.get("extmetadata") or {}
            lic = (ext.get("LicenseShortName") or {}).get("value")
            found.append(
                {
                    "title": trim_text(str(p.get("title") or "").replace("File:", ""), 90),
                    "download_url": url,
                    "url": url,
                    "preview_url": info.get("thumburl") or (url if media_type == "image" else None),
                    "source_url": info.get("descriptionurl"),
                    "mime": mime,
                    "width": info.get("width"),
                    "height": info.get("height"),
                    "size_bytes": info.get("size"),
                    "quality_tier": tier,
                    "source": "wikimedia",
                    "license": lic,
                    "attribution": f"Wikimedia Commons ({lic or 'check license'})",
                }
            )
        return found

    items = _query_once(query)
    if not items:
        relaxed = _relax_query_two_words(query)
        if relaxed:
            items = _query_once(relaxed)
            for it in items:
                it["relaxed_query"] = relaxed
    if media_type == "image":
        return rank_image_candidates(items, count)
    if media_type == "svg":
        items.sort(
            key=lambda x: (
                0 if 1_000 <= int(x.get("size_bytes") or 0) <= 500_000 else 1,
                int(x.get("size_bytes") or 0),
            )
        )
        return items[:count]
    if media_type == "audio":
        items.sort(key=lambda x: int(x.get("size_bytes") or 0))
        return items[:count]
    items.sort(
        key=lambda x: (
            0 if x.get("quality_tier") == "hd" else 1,
            0 if str(x.get("download_url") or "").lower().endswith((".mp4", ".webm")) else 1,
            -int(x.get("height") or 0),
        )
    )
    return items[:count]


def _pick_archive_mp4(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick sharpest playable H.264/MP4 <= 120MB (avoiding tiny 240p stubs)."""
    mp4s = [
        f
        for f in files
        if str(f.get("name", "")).lower().endswith(".mp4")
        and not str(f.get("name", "")).lower().endswith(".thumb.mp4")
    ]
    if not mp4s:
        return None
    sized: list[tuple[int, int, int, dict[str, Any]]] = []
    for f in mp4s:
        sz = int(f.get("size") or 0)
        h = int(f.get("height") or 0)
        fmt = str(f.get("format") or "").lower()
        is_h264 = 1 if ("h.264" in fmt or "mpeg4" in fmt or not fmt) else 0
        # Prefer <= 120MB, <= 1080p, >= 1MB, H.264; fallback to largest <= 120MB.
        if sz > 120_000_000:
            continue
        in_sweet_spot = 1 if (sz >= 1_000_000 and (h == 0 or h <= 1080)) else 0
        sized.append((in_sweet_spot, is_h264, h if h <= 1080 else 0, sz, f))  # type: ignore[arg-type]
    if not sized:
        mp4s.sort(key=lambda f: int(f.get("size") or 0))
        return mp4s[0]
    sized.sort(key=lambda t: (t[0], t[1], t[2], t[3]), reverse=True)
    return sized[0][4]


def search_archive_org_videos(
    query: str, count: int = 5, sort_mode: str = "relevance"
) -> list[dict[str, Any]]:
    import httpx

    params: dict[str, Any] = {
        "q": f"({query}) AND mediatype:movies",
        "fl[]": ["identifier", "title", "date", "description"],
        "rows": str(min(max(count * 2, 5), 12)),
        "page": "1",
        "output": "json",
    }
    if sort_mode == "downloads":
        params["sort[]"] = "downloads desc"
    resp = httpx.get(
        "https://archive.org/advancedsearch.php",
        params=params,
        headers={"User-Agent": WIKIMEDIA_USER_AGENT},
        timeout=15.0,
    )
    resp.raise_for_status()
    docs = resp.json().get("response", {}).get("docs") or []
    items: list[dict[str, Any]] = []
    for doc in docs:
        ident = doc.get("identifier")
        if not ident:
            continue
        mp4_url = None
        mp4_h = None
        try:
            meta = httpx.get(
                f"https://archive.org/metadata/{ident}",
                headers={"User-Agent": WIKIMEDIA_USER_AGENT},
                timeout=8.0,
            ).json()
            pick = _pick_archive_mp4(meta.get("files") or [])
            if pick:
                mp4_url = f"https://archive.org/download/{ident}/{pick['name']}"
                mp4_h = int(pick.get("height") or 0) or None
        except Exception:
            mp4_url = None
        if not mp4_url:
            continue
        items.append(
            {
                "id": ident,
                "title": trim_text(doc.get("title"), 90),
                "published_at": str(doc.get("date") or "")[:10],
                "download_url": mp4_url,
                "preview_url": f"https://archive.org/services/img/{ident}",
                "source_url": f"https://archive.org/details/{ident}",
                "height": mp4_h,
                "quality_tier": "hd" if (mp4_h and mp4_h >= 720) else "archival_sd",
                "source": "archive_org",
                "attribution": f"Internet Archive ({ident})",
            }
        )
        if len(items) >= count:
            break
    return items


def _query_tokens(query: str) -> set[str]:
    return {
        tok.strip(".,!?;:\"'()/-_").lower()
        for tok in str(query or "").split()
        if len(tok.strip(".,!?;:\"'()/-_")) >= 2 and tok.strip().lower() not in _STOPWORDS
    }


def _parse_smithsonian_3d_rows(payload: dict[str, Any], count: int = 6) -> list[dict[str, Any]]:
    rows = ((payload.get("response") or {}).get("rows")) or []
    scored: list[tuple[int, int, int, dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = row.get("url") or row.get("uri")
        if not url or not str(url).lower().split("?")[0].endswith(".glb"):
            continue
        fsize = int(row.get("file_size") or 0)
        if fsize > 45_000_000:
            continue
        qual = str(row.get("file_quality") or "").lower()
        qual_score = 2 if qual == "medium" else (1 if qual in ("high", "low") else 0)
        sweet_size = 1 if (0 < fsize <= 25_000_000) else 0
        title = trim_text(row.get("title") or row.get("file_name") or row.get("id"), 90)
        scored.append(
            (
                sweet_size,
                qual_score,
                -fsize,
                {
                    "id": row.get("id"),
                    "title": title,
                    "download_url": str(url),
                    "format": "glb",
                    "file_size": fsize or None,
                    "quality": row.get("file_quality"),
                    "license": "CC0",
                    "source": "smithsonian",
                    "attribution": "Smithsonian Open Access (CC0)",
                },
            )
        )
    scored.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
    return [x[3] for x in scored[:count]]


def search_smithsonian_3d_models(query: str, count: int = 6) -> list[dict[str, Any]]:
    import httpx

    resp = httpx.get(
        "https://3d-api.si.edu/api/v1.0/content/file/search",
        params={"q": query, "file_type": "glb", "rows": str(min(max(count * 3, 8), 20))},
        headers={"User-Agent": WIKIMEDIA_USER_AGENT, "Accept": "application/json"},
        timeout=6.0,
    )
    resp.raise_for_status()
    return _parse_smithsonian_3d_rows(resp.json(), count=count)


def _match_nasa_3d_tree(tree_payload: dict[str, Any], query: str, count: int = 6) -> list[dict[str, Any]]:
    from urllib.parse import quote

    q_toks = _query_tokens(query)
    if not q_toks:
        return []
    matches: list[tuple[int, int, int, dict[str, Any]]] = []
    for node in tree_payload.get("tree") or []:
        if not isinstance(node, dict) or node.get("type") != "blob":
            continue
        p = str(node.get("path") or "")
        if not p.lower().endswith(".glb"):
            continue
        sz = int(node.get("size") or 0)
        if sz > 45_000_000:
            continue
        p_low = p.lower()
        hits = sum(1 for tok in q_toks if tok in p_low)
        if hits <= 0:
            continue
        encoded = "/".join(quote(part) for part in p.split("/"))
        raw_url = f"https://raw.githubusercontent.com/nasa/NASA-3D-Resources/master/{encoded}"
        stem = Path(p).stem.replace("_", " ").replace("-", " ")
        matches.append(
            (
                hits,
                1 if (0 < sz <= 25_000_000) else 0,
                -sz,
                {
                    "id": p,
                    "title": trim_text(stem, 90),
                    "download_url": raw_url,
                    "format": "glb",
                    "file_size": sz or None,
                    "license": "Public Domain",
                    "source": "nasa_3d",
                    "attribution": "NASA 3D Resources (Public Domain)",
                },
            )
        )
    matches.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
    return [x[3] for x in matches[:count]]


def search_nasa_3d_models(query: str, brain_root: Path | None = None, count: int = 6) -> list[dict[str, Any]]:
    import time as _time

    import httpx

    cache_file = (brain_root / "cache" / "nasa_3d_tree.json") if brain_root else None
    tree_data: dict[str, Any] | None = None
    if cache_file and cache_file.exists():
        try:
            age_s = _time.time() - cache_file.stat().st_mtime
            if age_s < 7 * 86400:
                tree_data = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            tree_data = None
    if tree_data is None:
        resp = httpx.get(
            "https://api.github.com/repos/nasa/NASA-3D-Resources/git/trees/master?recursive=1",
            headers={"User-Agent": WIKIMEDIA_USER_AGENT, "Accept": "application/vnd.github+json"},
            timeout=15.0,
        )
        resp.raise_for_status()
        tree_data = resp.json()
        if cache_file:
            try:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(tree_data), encoding="utf-8")
            except Exception:
                pass
    return _match_nasa_3d_tree(tree_data, query, count=count)


def _extract_polyhaven_gltf_bundle(files_payload: dict[str, Any]) -> dict[str, Any] | None:
    """Extract main .gltf URL and include companion map from either nested or flat Poly Haven JSON."""
    gltf_root = files_payload.get("gltf")
    if not isinstance(gltf_root, dict):
        return None
    node: dict[str, Any] | None = None
    if isinstance(gltf_root.get("url"), str):
        node = gltf_root
    else:
        for res_key in ("1k", "2k", "4k"):
            cand = gltf_root.get(res_key)
            if isinstance(cand, dict):
                inner = cand.get("gltf") if isinstance(cand.get("gltf"), dict) else cand
                if isinstance(inner, dict) and isinstance(inner.get("url"), str):
                    node = inner
                    break
    if node is None:
        return None
    inc_raw = node.get("include")
    include_map: dict[str, str] = {}
    if isinstance(inc_raw, dict):
        for rel_k, meta in inc_raw.items():
            if isinstance(meta, dict) and isinstance(meta.get("url"), str):
                include_map[str(rel_k)] = str(meta["url"])
    return {
        "url": str(node["url"]),
        "size": int(node.get("size") or 0) or None,
        "include": include_map,
    }


def _match_polyhaven_catalog(catalog: dict[str, Any], query: str, count: int = 6) -> list[tuple[str, dict[str, Any]]]:
    q_toks = _query_tokens(query)
    if not q_toks:
        return []
    scored: list[tuple[int, int, str, dict[str, Any]]] = []
    for asset_id, meta in catalog.items():
        if not isinstance(meta, dict):
            continue
        haystack = " ".join(
            [
                str(asset_id),
                str(meta.get("name") or ""),
                " ".join(str(x) for x in (meta.get("categories") or [])),
                " ".join(str(x) for x in (meta.get("tags") or [])),
            ]
        ).lower()
        hits = sum(1 for tok in q_toks if tok in haystack)
        if hits <= 0:
            continue
        scored.append((hits, int(meta.get("download_count") or 0), str(asset_id), meta))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [(aid, m) for _h, _d, aid, m in scored[:count]]


def search_polyhaven_3d_models(
    query: str, brain_root: Path | None = None, count: int = 6
) -> list[dict[str, Any]]:
    import time as _time

    import httpx

    cache_file = (brain_root / "cache" / "polyhaven_models.json") if brain_root else None
    catalog: dict[str, Any] | None = None
    if cache_file and cache_file.exists():
        try:
            if (_time.time() - cache_file.stat().st_mtime) < 7 * 86400:
                catalog = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            catalog = None
    if catalog is None:
        resp = httpx.get(
            "https://api.polyhaven.com/assets",
            params={"t": "models"},
            headers={"User-Agent": WIKIMEDIA_USER_AGENT},
            timeout=15.0,
        )
        resp.raise_for_status()
        catalog = resp.json()
        if cache_file:
            try:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps(catalog), encoding="utf-8")
            except Exception:
                pass
    matched = _match_polyhaven_catalog(catalog, query, count=count)
    if not matched:
        return []

    def _fetch_one(pair: tuple[str, dict[str, Any]]) -> dict[str, Any] | None:
        aid, meta = pair
        try:
            fr = httpx.get(
                f"https://api.polyhaven.com/files/{aid}",
                headers={"User-Agent": WIKIMEDIA_USER_AGENT},
                timeout=12.0,
            )
            fr.raise_for_status()
            bundle = _extract_polyhaven_gltf_bundle(fr.json())
            if not bundle:
                return None
            return {
                "id": aid,
                "polyhaven_id": aid,
                "title": trim_text(meta.get("name") or aid.replace("_", " "), 90),
                "download_url": bundle["url"],
                "format": "gltf_bundle",
                "file_size": bundle.get("size"),
                "companion_count": len(bundle.get("include") or {}),
                "preview_url": f"https://cdn.polyhaven.com/asset_img/thumbs/{aid}.png?width=320",
                "license": "CC0",
                "source": "polyhaven",
                "attribution": "Powered by Poly Haven (CC0)",
            }
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=min(4, len(matched))) as pool:
        return [it for it in pool.map(_fetch_one, matched) if it is not None]


def search_poly_pizza_models(query: str, count: int = 6) -> list[dict[str, Any]]:
    from urllib.parse import quote

    import httpx

    api_key = os.environ.get("POLY_PIZZA_API_KEY")
    if not api_key or not query:
        return []
    resp = httpx.get(
        f"https://api.poly.pizza/v1.1/search/{quote(query)}",
        params={"Limit": min(max(count * 2, 6), 20)},
        headers={"x-auth-token": api_key, "User-Agent": WIKIMEDIA_USER_AGENT},
        timeout=15.0,
    )
    resp.raise_for_status()
    out: list[dict[str, Any]] = []
    for r in (resp.json().get("results") or [])[:count]:
        dl = r.get("Download") or r.get("download_url")
        if not dl:
            continue
        out.append(
            {
                "id": r.get("ID") or r.get("id"),
                "title": trim_text(r.get("Title") or r.get("title"), 90),
                "download_url": dl,
                "preview_url": r.get("Thumbnail") or r.get("thumbnail"),
                "format": "glb",
                "license": str(r.get("Licence") or r.get("license") or "CC-BY"),
                "source": "poly_pizza",
                "attribution": f"Poly Pizza ({r.get('Creator', {}).get('Username', 'creator') if isinstance(r.get('Creator'), dict) else 'creator'})",
            }
        )
    return out


def search_sketchfab_models(query: str, count: int = 6) -> list[dict[str, Any]]:
    import httpx

    token = os.environ.get("SKETCHFAB_API_TOKEN")
    if not token or not query:
        return []
    resp = httpx.get(
        "https://api.sketchfab.com/v3/search",
        params={"type": "models", "downloadable": "true", "archives_flavours": "true", "q": query, "count": min(count * 2, 24)},
        headers={"Authorization": f"Token {token}", "User-Agent": WIKIMEDIA_USER_AGENT},
        timeout=15.0,
    )
    resp.raise_for_status()
    out: list[dict[str, Any]] = []
    for r in (resp.json().get("results") or [])[:count]:
        uid = r.get("uid")
        if not uid:
            continue
        thumbs = ((r.get("thumbnails") or {}).get("images")) or []
        thumb = thumbs[0].get("url") if thumbs and isinstance(thumbs[0], dict) else None
        out.append(
            {
                "id": uid,
                "title": trim_text(r.get("name"), 90),
                "source_url": r.get("viewerUrl"),
                "preview_url": thumb,
                "download_url": f"https://api.sketchfab.com/v3/models/{uid}/download",
                "format": "sketchfab_api",
                "license": str((r.get("license") or {}).get("label") or "CC"),
                "source": "sketchfab",
                "attribution": f"Sketchfab ({(r.get('user') or {}).get('username', 'author')})",
            }
        )
    return out


def _call_paid_adapter(
    cfg: dict[str, Any], provider_name: str, query: str, count: int
) -> dict[str, Any]:
    import httpx

    adapters = cfg.get("paid_adapters") or []
    adapter = next((a for a in adapters if a.get("name") == provider_name), None)
    if not adapter:
        return {
            "ok": False,
            "summary": f"No hot-plug adapter named '{provider_name}' in providers.json.",
            "next_step_hint": "Check studio://providers or add the adapter with studio_knowledge(scope='providers').",
        }
    api_env = str(adapter.get("api_key_env") or "")
    api_key = os.environ.get(api_env, "") if api_env else ""
    if api_env and not api_key:
        return {"ok": False, "summary": f"Missing env secret `{api_env}` for '{provider_name}'."}
    url = str(adapter.get("endpoint") or "")
    method = str(adapter.get("method") or "POST").upper()
    headers = dict(adapter.get("headers") or {})
    if api_key:
        headers.setdefault("Authorization", f"Bearer {api_key}")
    body = {"query": query, "count": count}
    resp = httpx.request(
        method,
        url,
        json=body if method != "GET" else None,
        params=body if method == "GET" else None,
        headers=headers,
        timeout=30.0,
    )
    resp.raise_for_status()
    return {
        "ok": True,
        "summary": f"Hot-plug adapter '{provider_name}' responded ({resp.status_code}).",
        "data": {"provider": provider_name, "response": resp.json()},
    }


def _attach_visual_grid(
    project_dir: Path, items: list[dict[str, Any]], visual_preview: bool, label: str = "candidates_grid"
) -> list[dict[str, Any]]:
    if not visual_preview or not items:
        return []
    qc_dir = project_dir / "qc_reports"
    qc_dir.mkdir(parents=True, exist_ok=True)
    built = build_candidates_grid(items, qc_dir / f"{label}.jpg")
    if not built:
        return []
    _jpg, b64 = built
    return [{"inline_base64": b64, "mime_type": "image/jpeg", "label": label}]


def fetch_media(brain_root: Path, project_dir: Path, args: dict[str, Any]) -> dict[str, Any]:
    kind = str(args.get("kind", "sfx"))
    query = str(args.get("query", "")).strip()
    count = max(1, min(10, int(args.get("count", 5))))
    provider = args.get("provider")
    orientation = str(args.get("orientation") or "any").lower()
    instrumental_only = bool(args.get("instrumental_only", kind == "music"))
    visual_preview = bool(args.get("visual_preview", True))
    assets_dir = project_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    cfg = load_providers_config(brain_root)

    if kind == "vector_svg" and query:
        merged_svg: list[dict[str, Any]] = []
        seen_svg: set[str] = set()
        used_svg: list[str] = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs_svg: dict[str, Any] = {}
            if provider in (None, "openverse", "openverse_svg"):
                futs_svg["openverse"] = pool.submit(search_openverse_svgs, query, count)
            if provider in (None, "wikimedia", "wikimedia_svg"):
                futs_svg["wikimedia"] = pool.submit(search_wikimedia_media, query, "svg", count)
            for pname, fut in futs_svg.items():
                try:
                    hits = fut.result()
                except Exception:
                    hits = []
                if hits:
                    used_svg.append(pname)
                for it in hits:
                    du = str(it.get("download_url") or "")
                    if du and du not in seen_svg:
                        seen_svg.add(du)
                        merged_svg.append(it)
        if merged_svg:
            top_svg = merged_svg[:count]
            media_svg = _attach_visual_grid(project_dir, top_svg, visual_preview, label="vectors_svg_grid")
            return {
                "ok": True,
                "summary": f"Found {len(top_svg)} technical vector SVG(s) across {', '.join(used_svg)} for '{query}'.",
                "next_step_hint": "Call ingest_asset(asset_kind='svg', data=download_url, filename='<slug>.svg') to sanitize into assets/vectors/ and inspect svg_meta, then animate via @primitives <SvgStage src={staticFile(static_file_path)} />.",
                "data": {"provider": "vector_svg_multi", "providers_used": used_svg, "items": top_svg},
                "media": media_svg,
            }
        return {
            "ok": True,
            "summary": f"No vector SVG diagrams matched '{query}'.",
            "next_step_hint": "Try a broader English diagram keyword (e.g. 'Saturn V diagram', 'nuclear reactor'), or fall back to model_3d / real photography.",
            "data": {"items": []},
        }

    if kind == "model_3d" and query:
        merged_3d: list[dict[str, Any]] = []
        seen_3d: set[str] = set()
        used_3d: list[str] = []
        with ThreadPoolExecutor(max_workers=5) as pool:
            futs_3d: dict[str, Any] = {}
            if provider in (None, "smithsonian"):
                futs_3d["smithsonian"] = pool.submit(search_smithsonian_3d_models, query, count)
            if provider in (None, "nasa_3d"):
                futs_3d["nasa_3d"] = pool.submit(search_nasa_3d_models, query, brain_root, count)
            if provider in (None, "polyhaven"):
                futs_3d["polyhaven"] = pool.submit(search_polyhaven_3d_models, query, brain_root, count)
            if (provider in (None, "poly_pizza")) and os.environ.get("POLY_PIZZA_API_KEY"):
                futs_3d["poly_pizza"] = pool.submit(search_poly_pizza_models, query, count)
            if (provider in (None, "sketchfab")) and os.environ.get("SKETCHFAB_API_TOKEN"):
                futs_3d["sketchfab"] = pool.submit(search_sketchfab_models, query, count)
            for pname, fut in futs_3d.items():
                try:
                    hits = fut.result()
                except Exception:
                    hits = []
                if hits:
                    used_3d.append(pname)
                for it in hits:
                    du = str(it.get("download_url") or "")
                    if du and du not in seen_3d:
                        seen_3d.add(du)
                        merged_3d.append(it)
        if merged_3d:
            top_3d = merged_3d[:count]
            media_3d = _attach_visual_grid(project_dir, top_3d, visual_preview, label="models_3d_grid")
            return {
                "ok": True,
                "summary": f"Found {len(top_3d)} 3D model(s) across {', '.join(used_3d)} for '{query}'.",
                "next_step_hint": "Call ingest_asset(asset_kind='model_3d', data=download_url, filename='<slug>.glb' or 'polyhaven:<id>'), then render via @primitives <NormalizedGLTF> or <CutawayModel3D> using staticFile(static_file_path).",
                "data": {"provider": "model_3d_multi", "providers_used": used_3d, "items": top_3d},
                "media": media_3d,
            }
        return {
            "ok": True,
            "summary": f"No CC0/open 3D models matched '{query}'.",
            "next_step_hint": "Try a broader English object keyword, or pivot to real video footage + <ParallaxPhoto25D> / focused 2D micro-art (optional keys: POLY_PIZZA_API_KEY, SKETCHFAB_API_TOKEN).",
            "data": {
                "items": [],
                "optional_keys_configured": {
                    "poly_pizza": bool(os.environ.get("POLY_PIZZA_API_KEY")),
                    "sketchfab": bool(os.environ.get("SKETCHFAB_API_TOKEN")),
                },
            },
        }

    if kind == "provider_api" and provider:
        try:
            return _call_paid_adapter(cfg, str(provider), query, count)
        except Exception as exc:
            return {"ok": False, "summary": f"Hot-plug adapter failed: {exc}"}

    if kind in ("sfx", "music"):
        # Local library ONLY when explicitly requested OR as final fallback (never shadow real APIs).
        lib_dir = brain_root / "library" / ("sfx" if kind == "sfx" else "music_cc0")
        if provider == "local":
            if lib_dir.exists():
                matches = [
                    p
                    for p in sorted(lib_dir.iterdir())
                    if p.is_file() and (not query or query.lower() in p.name.lower())
                ][:count]
                if matches:
                    return {
                        "ok": True,
                        "summary": f"Found {len(matches)} local CC0 {kind} assets for '{query}'.",
                        "data": {
                            "provider": "local",
                            "items": [{"name": m.name, "path": str(m)} for m in matches],
                        },
                    }

        # Music priority: optional Jamendo API -> keyless Openverse (category=music / Jamendo) -> Freesound (anti-drone).
        if kind == "music" and query and provider in (None, "jamendo"):
            try:
                j_items = search_jamendo_music(query, count=count, instrumental_only=instrumental_only)
                if j_items:
                    return {
                        "ok": True,
                        "summary": f"Found {len(j_items)} Jamendo music track(s) for '{query}'.",
                        "next_step_hint": "Ingest chosen download_url to assets/music.mp3, then call audio_and_timing(action='detect_beats_and_drops') to check rhythmic_clarity, drone_warning, vocal_warning, and best_start_s.",
                        "data": {"provider": "jamendo", "instrumental_only": instrumental_only, "items": j_items},
                    }
            except Exception:
                pass

        if kind == "music" and query and provider in (None, "openverse", "jamendo"):
            try:
                ov_items = search_openverse_audio(
                    query, kind="music", count=count, instrumental_only=instrumental_only
                )
                if ov_items:
                    return {
                        "ok": True,
                        "summary": f"Found {len(ov_items)} Openverse/Jamendo music track(s) for '{query}'.",
                        "next_step_hint": "Ingest chosen download_url to assets/music.mp3, then call audio_and_timing(action='detect_beats_and_drops') to check rhythmic_clarity, drone_warning, vocal_warning, and best_start_s.",
                        "data": {"provider": "openverse", "instrumental_only": instrumental_only, "items": ov_items},
                    }
            except Exception:
                pass

        fs_key = os.environ.get("FREESOUND_API_KEY")
        if fs_key and query and provider in (None, "freesound"):
            try:
                import httpx

                dur_filter = "duration:[25 TO 300]" if kind == "music" else "duration:[0.1 TO 8]"
                wants_dark = _query_wants_dark_ambient(query)

                def _fs_search(q_base: str) -> list[dict[str, Any]]:
                    # Avoid breaking multi-word AND queries with 'instrumental'; exclude drone/horror tags for normal music.
                    if kind == "music" and not wants_dark:
                        fs_q = f"{q_base} -tag:drone -tag:horror -tag:creepy -tag:haunted -tag:scary -tag:noise -tag:hum"
                    else:
                        fs_q = q_base
                    resp = httpx.get(
                        "https://freesound.org/apiv2/search/text/",
                        params={
                            "query": fs_q,
                            "filter": dur_filter,
                            "sort": "score" if kind == "music" else "downloads_desc",
                            "page_size": min(max(count * 3, 10), 20),
                            "fields": "id,name,duration,previews,license,tags,description,num_downloads,avg_rating",
                        },
                        headers={"Authorization": f"Token {fs_key}"},
                        timeout=15.0,
                    )
                    resp.raise_for_status()
                    out: list[dict[str, Any]] = []
                    for r in resp.json().get("results") or []:
                        tags = [str(t).lower() for t in (r.get("tags") or [])][:12]
                        title_str = trim_text(r.get("name"), 80)
                        if kind == "music" and instrumental_only and any(t in VOCAL_TAGS for t in tags):
                            continue
                        if kind == "music" and not wants_dark and any(t in DRONE_HORROR_TAGS for t in tags):
                            continue
                        mood_bonus = 0
                        if kind == "music":
                            mood_excl, mood_bonus = music_mood_penalty(query, tags, title_str)
                            if mood_excl:
                                continue
                        prev_url = (r.get("previews") or {}).get("preview-hq-mp3")
                        if not prev_url:
                            continue
                        out.append(
                            {
                                "id": r.get("id"),
                                "title": title_str,
                                "duration": round(float(r.get("duration") or 0.0), 2),
                                "preview_url": prev_url,
                                "download_url": prev_url,
                                "tags": tags,
                                "description": trim_text(r.get("description"), 140),
                                "num_downloads": r.get("num_downloads"),
                                "avg_rating": round(float(r.get("avg_rating") or 0.0), 2),
                                "license": r.get("license"),
                                "source": "freesound",
                                "_rank": mood_bonus,
                            }
                        )
                    out.sort(key=lambda x: x.get("_rank", 0), reverse=True)
                    for it in out:
                        it.pop("_rank", None)
                    return out[:count]

                items = _fs_search(query)
                relaxed_fs: str | None = None
                if not items:
                    relaxed_fs = _relax_query_two_words(query)
                    if relaxed_fs:
                        items = _fs_search(relaxed_fs)
                if items:
                    payload_data: dict[str, Any] = {
                        "provider": "freesound",
                        "instrumental_only": instrumental_only,
                        "items": items,
                    }
                    if relaxed_fs:
                        payload_data["relaxed_query"] = relaxed_fs
                    return {
                        "ok": True,
                        "summary": f"Found {len(items)} Freesound {kind} items for '{relaxed_fs or query}'.",
                        "next_step_hint": "Ingest chosen download_url to assets/music.mp3 (or sfx), then call audio_and_timing(action='detect_beats_and_drops') to check rhythmic_clarity, drone_warning, and best_start_s.",
                        "data": payload_data,
                    }
            except Exception:
                pass

        if kind == "sfx" and query and provider in (None, "openverse"):
            try:
                ov_items = search_openverse_audio(
                    query, kind="sfx", count=count, instrumental_only=False
                )
                if ov_items:
                    return {
                        "ok": True,
                        "summary": f"Found {len(ov_items)} Openverse SFX items for '{query}'.",
                        "next_step_hint": "Ingest chosen download_url to assets/sfx.mp3.",
                        "data": {"provider": "openverse", "instrumental_only": False, "items": ov_items},
                    }
            except Exception:
                pass

        if kind == "sfx" and query and provider in (None, "wikimedia_audio", "wikimedia"):
            try:
                wm_audio = search_wikimedia_media(query, media_type="audio", count=count)
                if wm_audio:
                    return {
                        "ok": True,
                        "summary": f"Found {len(wm_audio)} Wikimedia Commons audio SFX item(s) for '{query}'.",
                        "next_step_hint": "Ingest chosen download_url to assets/sfx.<ext> and cue via assemble_and_master(sfx_events=[...]).",
                        "data": {"provider": "wikimedia_audio", "instrumental_only": False, "items": wm_audio},
                    }
            except Exception:
                pass

        # Final local fallback if external APIs returned nothing.
        if lib_dir.exists():
            matches = [
                p
                for p in sorted(lib_dir.iterdir())
                if p.is_file() and (not query or query.lower() in p.name.lower())
            ][:count]
            if matches:
                return {
                    "ok": True,
                    "summary": f"Fallback: found {len(matches)} local CC0 {kind} assets for '{query}'.",
                    "data": {
                        "provider": "local_fallback",
                        "items": [{"name": m.name, "path": str(m)} for m in matches],
                    },
                }

    # --- Tier-1 public documentary sources FIRST, then Tier-3 generic stock (Pexels/Pixabay) ---
    if kind in ("stock_video", "stock_image") and query:
        import httpx

        # 1. Parallel multi-source stock_image discovery when no explicit provider is forced (Tier-1 + Pexels/Pixabay)
        if kind == "stock_image" and provider is None:
            pexels_key_i = os.environ.get("PEXELS_API_KEY")

            def _q_pexels_img() -> list[dict[str, Any]]:
                if not pexels_key_i:
                    return []
                p_params: dict[str, Any] = {"query": query, "per_page": min(max(count, 4), 8)}
                if orientation in ("portrait", "landscape", "square"):
                    p_params["orientation"] = orientation
                r_px = httpx.get(
                    "https://api.pexels.com/v1/search",
                    params=p_params,
                    headers={"Authorization": pexels_key_i},
                    timeout=12.0,
                )
                r_px.raise_for_status()
                out_px: list[dict[str, Any]] = []
                for x in (r_px.json().get("photos") or [])[:count]:
                    src = x.get("src") or {}
                    du = src.get("large2x") or src.get("original") or src.get("large")
                    if not du:
                        continue
                    out_px.append(
                        {
                            "id": x.get("id"),
                            "title": trim_text(x.get("alt") or query, 90),
                            "source": "pexels",
                            "tier": 3,
                            "quality_tier": "hd",
                            "page_url": x.get("url"),
                            "preview_url": src.get("medium") or src.get("large"),
                            "download_url": du,
                            "width": x.get("width"),
                            "height": x.get("height"),
                        }
                    )
                return out_px

            merged_imgs: list[dict[str, Any]] = []
            seen_img_urls: set[str] = set()
            img_providers_used: list[str] = []
            with ThreadPoolExecutor(max_workers=4) as pool:
                futs_i = {
                    "wikimedia": pool.submit(search_wikimedia_media, query, "image", max(3, count)),
                    "nasa": pool.submit(search_nasa_media, query, "image", max(3, count)),
                    "openverse": pool.submit(search_openverse_images, query, max(3, count)),
                    "pexels": pool.submit(_q_pexels_img),
                }
                for pname, fut in futs_i.items():
                    try:
                        res_list = fut.result()
                    except Exception:
                        res_list = []
                    if res_list:
                        img_providers_used.append(pname)
                    for it in res_list:
                        du = str(it.get("download_url") or "")
                        if du and du not in seen_img_urls and not is_watermarked_url(du):
                            seen_img_urls.add(du)
                            merged_imgs.append(it)

            if merged_imgs:
                q_toks = _query_tokens(query)

                def _img_score(it: dict[str, Any]) -> tuple[int, int, int, int]:
                    txt = f"{it.get('title') or ''} {it.get('download_url') or ''}".lower()
                    rel = sum(1 for tok in q_toks if tok in txt)
                    is_t1 = 1 if int(it.get("tier") or 1) == 1 else 0
                    is_hd = 1 if it.get("quality_tier") == "hd" else 0
                    return (rel, is_t1, is_hd, int(it.get("width") or 0))

                merged_imgs.sort(key=_img_score, reverse=True)
                top_imgs = merged_imgs[:count]
                media = _attach_visual_grid(project_dir, top_imgs, visual_preview)
                return {
                    "ok": True,
                    "summary": f"Found {len(top_imgs)} image(s) across {', '.join(img_providers_used)} for '{query}'.",
                    "next_step_hint": "Inspect numbered candidates_grid.jpg before ingesting the best URL.",
                    "data": {"provider": "multi_tier1", "providers_used": img_providers_used, "items": top_imgs},
                    "media": media,
                }

        # 1b. Explicit single-provider documentary sources
        if kind == "stock_image" and provider == "wikimedia":
            try:
                items = search_wikimedia_media(query, media_type="image", count=count)
                if items:
                    media = _attach_visual_grid(project_dir, items, visual_preview)
                    return {
                        "ok": True,
                        "summary": f"Found {len(items)} Wikimedia Commons images for '{query}' (Tier 1).",
                        "next_step_hint": "Inspect numbered candidates_grid.jpg before ingesting the best URL.",
                        "data": {"provider": "wikimedia", "items": items},
                        "media": media,
                    }
            except Exception:
                pass

        if kind == "stock_image" and provider == "openverse":
            try:
                items = search_openverse_images(query, count=count)
                if items:
                    media = _attach_visual_grid(project_dir, items, visual_preview)
                    return {
                        "ok": True,
                        "summary": f"Found {len(items)} Openverse images for '{query}' (Tier 1).",
                        "next_step_hint": "Inspect numbered candidates_grid.jpg before ingesting the best URL.",
                        "data": {"provider": "openverse", "items": items},
                        "media": media,
                    }
            except Exception:
                pass

        # Parallel multi-source Tier-1 video discovery when no explicit provider is forced.
        if kind == "stock_video" and provider is None:
            def _q_nasa() -> list[dict[str, Any]]:
                return search_nasa_media(query, media_type="video", count=count)

            merged: list[dict[str, Any]] = []
            seen_urls: set[str] = set()
            providers_used: list[str] = []
            with ThreadPoolExecutor(max_workers=4) as pool:
                futs = {
                    "nasa": pool.submit(_q_nasa),
                    "wikimedia": pool.submit(search_wikimedia_media, query, "video", count),
                    "archive_org": pool.submit(search_archive_org_videos, query, count, "relevance"),
                }
                if os.environ.get("DVIDS_API_KEY"):
                    futs["dvids"] = pool.submit(search_dvids_videos, query, count)
                for pname, fut in futs.items():
                    try:
                        res_list = fut.result()
                    except Exception:
                        res_list = []
                    if res_list:
                        providers_used.append(pname)
                    for it in res_list:
                        du = str(it.get("download_url") or "")
                        if du and du not in seen_urls:
                            seen_urls.add(du)
                            it.setdefault("tier", 1)
                            merged.append(it)

            def _is_hd_mp4_webm(it: dict[str, Any]) -> bool:
                du = str(it.get("download_url") or "").lower().split("?")[0]
                return it.get("quality_tier") == "hd" and du.endswith((".mp4", ".webm"))

            tier1_hd_count = sum(1 for it in merged if _is_hd_mp4_webm(it))
            if tier1_hd_count < 2:
                backfill_limit = min(3, count)
                px_key = os.environ.get("PEXELS_API_KEY")
                if px_key:
                    try:
                        params_px: dict[str, Any] = {"query": query, "per_page": backfill_limit}
                        if orientation in ("portrait", "landscape", "square"):
                            params_px["orientation"] = orientation
                        r_px = httpx.get(
                            "https://api.pexels.com/videos/search",
                            params=params_px,
                            headers={"Authorization": px_key},
                            timeout=12.0,
                        )
                        r_px.raise_for_status()
                        px_added = 0
                        for x in (r_px.json().get("videos") or [])[:backfill_limit]:
                            best = _pick_pexels_video_file(x.get("video_files") or [])
                            du = best.get("link") if best else None
                            if du and du not in seen_urls:
                                seen_urls.add(du)
                                pics = [
                                    str(p.get("picture"))
                                    for p in (x.get("video_pictures") or [])
                                    if isinstance(p, dict) and p.get("picture")
                                ]
                                w_val = int((best.get("width") if best else None) or x.get("width") or 0)
                                h_val = int((best.get("height") if best else None) or x.get("height") or 0)
                                min_dim = min(w_val, h_val) if (w_val > 0 and h_val > 0) else max(w_val, h_val)
                                merged.append(
                                    {
                                        "id": x.get("id"),
                                        "source": "pexels",
                                        "tier": 3,
                                        "quality_tier": "hd" if min_dim >= 720 else "archival_sd",
                                        "page_url": x.get("url"),
                                        "preview_url": x.get("image"),
                                        "video_pictures": pics[:8],
                                        "download_url": du,
                                        "width": w_val or None,
                                        "height": h_val or None,
                                        "duration": x.get("duration"),
                                    }
                                )
                                px_added += 1
                        if px_added:
                            providers_used.append("pexels_tier3")
                    except Exception:
                        pass
                pb_key = os.environ.get("PIXABAY_API_KEY")
                if pb_key and sum(1 for it in merged if _is_hd_mp4_webm(it)) < 2:
                    try:
                        r_pb = httpx.get(
                            "https://pixabay.com/api/videos/",
                            params={"key": pb_key, "q": query, "per_page": max(3, backfill_limit)},
                            timeout=12.0,
                        )
                        r_pb.raise_for_status()
                        pb_added = 0
                        for h_it in (r_pb.json().get("hits") or [])[:backfill_limit]:
                            best_v = _pick_pixabay_video(h_it.get("videos") or {})
                            du = best_v.get("url") if best_v else None
                            if du and du not in seen_urls:
                                seen_urls.add(du)
                                w_val = int((best_v.get("width") if best_v else None) or 0)
                                h_val = int((best_v.get("height") if best_v else None) or 0)
                                min_dim = min(w_val, h_val) if (w_val > 0 and h_val > 0) else max(w_val, h_val)
                                merged.append(
                                    {
                                        "id": h_it.get("id"),
                                        "source": "pixabay",
                                        "tier": 3,
                                        "quality_tier": "hd" if min_dim >= 720 else "archival_sd",
                                        "page_url": h_it.get("pageURL"),
                                        "preview_url": h_it.get("userImageURL") or h_it.get("thumbnail"),
                                        "download_url": du,
                                        "width": w_val or None,
                                        "height": h_val or None,
                                        "duration": h_it.get("duration"),
                                    }
                                )
                                pb_added += 1
                        if pb_added:
                            providers_used.append("pixabay_tier3")
                    except Exception:
                        pass

            if merged:
                def _vid_rank(it: dict[str, Any]) -> tuple[int, int, int]:
                    du = str(it.get("download_url") or "").lower().split("?")[0]
                    is_mp4 = 0 if du.endswith(".mp4") else (1 if du.endswith(".webm") else 2)
                    t_val = int(it.get("tier") or 1)
                    if t_val == 1 and it.get("quality_tier") == "hd" and is_mp4 <= 1:
                        bucket = 0
                    elif t_val == 3 and it.get("quality_tier") == "hd":
                        bucket = 1
                    else:
                        bucket = 2
                    return (bucket, is_mp4, -int(it.get("height") or 0))

                merged.sort(key=_vid_rank)
                top_items = merged[:count]
                media = _attach_visual_grid(project_dir, top_items, visual_preview)
                return {
                    "ok": True,
                    "summary": f"Found {len(top_items)} video(s) across {', '.join(providers_used)} for '{query}'.",
                    "next_step_hint": "Inspect candidates_grid.jpg (tier=1 documentary vs tier=3 generic stock HD), ingest chosen video, then call inspect_video for exact trim_start_s.",
                    "data": {"provider": "multi_tier1", "providers_used": providers_used, "items": top_items},
                    "media": media,
                }

        if kind == "stock_video" and provider == "archive_org":
            try:
                items = search_archive_org_videos(query, count=count, sort_mode="relevance")
                if items:
                    media = _attach_visual_grid(project_dir, items, visual_preview)
                    return {
                        "ok": True,
                        "summary": f"Found {len(items)} Internet Archive videos for '{query}' (Tier 1).",
                        "next_step_hint": "Inspect candidates_grid.jpg, ingest chosen .mp4, then call inspect_video for exact trim_start_s.",
                        "data": {"provider": "archive_org", "items": items},
                        "media": media,
                    }
            except Exception:
                pass

        if kind == "stock_video" and provider == "dvids":
            try:
                items = search_dvids_videos(query, count=count)
                if items:
                    media = _attach_visual_grid(project_dir, items, visual_preview)
                    return {
                        "ok": True,
                        "summary": f"Found {len(items)} DVIDS HD videos for '{query}' (Tier 1 Public Domain).",
                        "data": {"provider": "dvids", "items": items},
                        "media": media,
                    }
            except Exception:
                pass

        if kind == "stock_video" and provider == "wikimedia":
            try:
                items = search_wikimedia_media(query, media_type="video", count=count)
                if items:
                    media = _attach_visual_grid(project_dir, items, visual_preview)
                    return {
                        "ok": True,
                        "summary": f"Found {len(items)} Wikimedia Commons videos for '{query}' (Tier 1).",
                        "data": {"provider": "wikimedia", "items": items},
                        "media": media,
                    }
            except Exception:
                pass

        if provider in (None, "nasa"):
            try:
                nasa_type = "video" if kind == "stock_video" else "image"
                items = search_nasa_media(query, media_type=nasa_type, count=count)
                if items:
                    media = _attach_visual_grid(project_dir, items, visual_preview)
                    return {
                        "ok": True,
                        "summary": f"Found {len(items)} NASA {nasa_type} items for '{query}' (Tier 1).",
                        "next_step_hint": "Inspect candidates_grid.jpg before ingesting.",
                        "data": {"provider": "nasa", "items": items},
                        "media": media,
                    }
            except Exception:
                pass

        # 2. Tier-3 generic stock (Pexels / Pixabay) for mood/illustration or explicit request
        pexels_key = os.environ.get("PEXELS_API_KEY")
        if pexels_key and provider in (None, "pexels"):
            try:
                url = (
                    "https://api.pexels.com/videos/search"
                    if kind == "stock_video"
                    else "https://api.pexels.com/v1/search"
                )
                params: dict[str, Any] = {"query": query, "per_page": min(count, 10)}
                if orientation in ("portrait", "landscape", "square"):
                    params["orientation"] = orientation
                resp = httpx.get(
                    url,
                    params=params,
                    headers={"Authorization": pexels_key},
                    timeout=15.0,
                )
                resp.raise_for_status()
                data = resp.json()
                raw_items = data.get("videos" if kind == "stock_video" else "photos") or []
                items = []
                for x in raw_items[:count]:
                    if kind == "stock_video":
                        best = _pick_pexels_video_file(x.get("video_files") or [])
                        pics = [
                            str(p.get("picture"))
                            for p in (x.get("video_pictures") or [])
                            if isinstance(p, dict) and p.get("picture")
                        ]
                        items.append(
                            {
                                "id": x.get("id"),
                                "source": "pexels",
                                "page_url": x.get("url"),
                                "preview_url": x.get("image"),
                                "video_pictures": pics[:8],
                                "download_url": best.get("link") if best else None,
                                "width": best.get("width") if best else x.get("width"),
                                "height": best.get("height") if best else x.get("height"),
                                "duration": x.get("duration"),
                            }
                        )
                    else:
                        src = x.get("src") or {}
                        items.append(
                            {
                                "id": x.get("id"),
                                "source": "pexels",
                                "page_url": x.get("url"),
                                "preview_url": src.get("medium") or src.get("large"),
                                "download_url": src.get("large2x")
                                or src.get("original")
                                or src.get("large"),
                                "width": x.get("width"),
                                "height": x.get("height"),
                            }
                        )
                if items:
                    media = _attach_visual_grid(project_dir, items, visual_preview)
                    return {
                        "ok": True,
                        "summary": f"Found {len(items)} Pexels {kind} items for '{query}' (Tier 3 generic stock).",
                        "next_step_hint": "Inspect candidates_grid.jpg (Pexels videos show 3-beat start/mid/end strips) before ingesting.",
                        "data": {"provider": "pexels", "tier": 3, "items": items},
                        "media": media,
                    }
            except Exception:
                pass

        pixabay_key = os.environ.get("PIXABAY_API_KEY")
        if pixabay_key and provider in (None, "pixabay"):
            try:
                url = (
                    "https://pixabay.com/api/videos/"
                    if kind == "stock_video"
                    else "https://pixabay.com/api/"
                )
                params = {"key": pixabay_key, "q": query, "per_page": max(3, min(count, 10))}
                if kind == "stock_image" and orientation in ("vertical", "portrait"):
                    params["orientation"] = "vertical"
                elif kind == "stock_image" and orientation in ("horizontal", "landscape"):
                    params["orientation"] = "horizontal"
                resp = httpx.get(url, params=params, timeout=15.0)
                resp.raise_for_status()
                hits = (resp.json().get("hits") or [])[:count]
                items = []
                for h in hits:
                    if kind == "stock_video":
                        best_v = _pick_pixabay_video(h.get("videos") or {})
                        items.append(
                            {
                                "id": h.get("id"),
                                "source": "pixabay",
                                "page_url": h.get("pageURL"),
                                "preview_url": h.get("userImageURL") or h.get("thumbnail"),
                                "download_url": best_v.get("url") if best_v else None,
                                "width": best_v.get("width") if best_v else None,
                                "height": best_v.get("height") if best_v else None,
                                "duration": h.get("duration"),
                            }
                        )
                    else:
                        items.append(
                            {
                                "id": h.get("id"),
                                "source": "pixabay",
                                "page_url": h.get("pageURL"),
                                "preview_url": h.get("webformatURL"),
                                "download_url": h.get("largeImageURL") or h.get("webformatURL"),
                                "width": h.get("imageWidth"),
                                "height": h.get("imageHeight"),
                            }
                        )
                if items:
                    media = _attach_visual_grid(project_dir, items, visual_preview)
                    return {
                        "ok": True,
                        "summary": f"Found {len(items)} Pixabay {kind} items for '{query}' (Tier 3 generic stock).",
                        "next_step_hint": "Inspect candidates_grid.jpg before ingesting.",
                        "data": {"provider": "pixabay", "tier": 3, "items": items},
                        "media": media,
                    }
            except Exception:
                pass

    optional_keys = {
        "pexels": bool(os.environ.get("PEXELS_API_KEY")),
        "pixabay": bool(os.environ.get("PIXABAY_API_KEY")),
        "freesound": bool(os.environ.get("FREESOUND_API_KEY")),
    }
    return {
        "ok": True,
        "summary": f"No {kind} matched '{query}'. Public Tier-1, Openverse/Freesound, and stock sources checked.",
        "next_step_hint": "Try a broader English keyword or use research_and_trends(action='find_real_media').",
        "data": {"items": [], "optional_keys_configured": optional_keys},
    }
