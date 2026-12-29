"""Gate 1 Structural Anti-Slop Lint, Gate 3 Single-Pass FFmpeg Audit, Contact Sheet & Audio Chart."""

from __future__ import annotations

import base64
import io
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from modal_studio.config import DELIVERY_PROFILES, SAFE_ZONES
from modal_studio.engines import director_xray

SLOP_PHRASES = (
    "delve",
    "testament",
    "tapestry",
    "trong thời đại hiện đại ngày nay",
    "hãy cùng khám phá",
    "trong thế giới ngày nay",
    "không ngừng phát triển",
)

CONTRAST_SLOP_RE = re.compile(
    r"(không chỉ là\b.{3,60}\bmà còn là\b|it'?s not just\b.{3,50}\bit'?s\b)",
    re.IGNORECASE,
)
RULE_OF_THREE_RE = re.compile(r"\b\w+,\s+\w+,\s+(?:và|and)\s+\w+\b", re.IGNORECASE)
FLOURISH_ENDING_RE = re.compile(
    r"(chìa khóa thành công|hành trình mới bắt đầu|tương lai tươi sáng|the future belongs to|unlock your potential)\s*[.!]*$",
    re.IGNORECASE,
)
NUMBER_OR_FACT_RE = re.compile(
    r"\d+([.,]\d+)?\s*(%|s|ms|m|km|kg|gb|mb|x|đ|usd|\$|lần|năm|giây|phút)?", re.IGNORECASE
)


_CAP_TERMINAL_RE = re.compile(r'[.!?…]["”’\')\]]*$')
_CAP_CLAUSE_RE = re.compile(r'[,;:—–]["”’\')\]]*$')
_CAP_NO_BREAK_AFTER = frozenset({
    "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín", "mười",
    "trăm", "nghìn", "ngàn", "triệu", "tỷ", "số", "chiếc", "cái", "con",
    "người", "cuộn", "hộp", "bình", "tấm", "bức", "bộ", "mảng", "hạt", "tia", "cuộc",
    "những", "các", "mọi", "mỗi", "từng", "cả", "mấy", "vài", "nhiều", "ít",
    "không", "chưa", "đã", "đang", "sẽ", "vừa", "vẫn", "chỉ", "rất", "quá",
    "khá", "lại", "cũng", "còn", "sắp", "phải", "cần", "bị", "được", "là", "có",
    "của", "và", "nhưng", "hoặc", "hay", "mà", "vì", "nên", "khi", "để",
    "nếu", "dù", "tuy", "như", "trong", "trên", "dưới", "giữa", "trước", "sau",
    "ngoài", "với", "cho", "từ", "đến", "tới", "về", "tại", "theo", "bằng", "sang", "qua",
    "an", "tử", "hướng", "thành", "thất", "hành", "phi", "đổ", "dự", "nghịch",
    "băng", "ống", "túi", "bìa", "kỹ", "điểm", "ngôi", "nhân", "trái", "mặt", "thái",
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "with", "from", "by", "and", "or", "but", "not", "no",
})
_CAP_PREFER_BEFORE = frozenset({
    "và", "nhưng", "hoặc", "mà", "vì", "nên", "khi", "để", "nếu", "dù", "tuy",
    "trong", "trên", "dưới", "giữa", "trước", "sau", "với", "cho", "từ", "đến", "tới", "tại",
    "and", "but", "or", "because", "when", "while", "with", "from", "into",
})


def _cap_norm(raw: str) -> str:
    return raw.strip().strip('"“‘\'([”’)].,!?;:…—–-').lower()


def _cap_is_proper(raw: str) -> bool:
    s = raw.strip().lstrip('"“‘\'([')
    return bool(s) and s[0] != s[0].lower() and s[0] == s[0].upper()


def _cap_is_num(raw: str) -> bool:
    return bool(re.fullmatch(r"\d+(?:[.,]\d+)?", raw.strip().rstrip(".,!?;:…—–")))


def _cap_boundary_cost(prev: dict[str, Any], nxt: dict[str, Any], is_interior: bool) -> float:
    pt = str(prev["text"])
    nt = str(nxt["text"])
    if _CAP_TERMINAL_RE.search(pt):
        return -120.0
    cost = -42.0 if _CAP_CLAUSE_RE.search(pt) else 0.0
    gap_ms = float(nxt["from_ms"]) - float(prev["to_ms"])
    if gap_ms >= 160.0:
        cost -= 26.0
    elif gap_ms >= 100.0:
        cost -= 14.0
    pnorm, nnorm = _cap_norm(pt), _cap_norm(nt)
    if pnorm in _CAP_NO_BREAK_AFTER:
        cost += 55.0
    if nnorm in _CAP_PREFER_BEFORE:
        cost -= 18.0
    if is_interior and _cap_is_proper(pt) and (_cap_is_proper(nt) or _cap_is_num(nt)):
        cost += 60.0
    if _cap_is_num(pt) and len(nnorm) <= 5:
        cost += 45.0
    return cost


def _cap_join_len(toks: list[dict[str, Any]], start: int = 0, end: int | None = None) -> int:
    stop = len(toks) if end is None else end
    if stop <= start:
        return 0
    return sum(len(str(toks[i]["text"])) for i in range(start, stop)) + (stop - start - 1)


def _cap_choose_line_break(toks: list[dict[str, Any]], max_chars_per_line: int, max_lines: int) -> int:
    n = len(toks)
    if max_lines < 2 or n < 2 or _cap_join_len(toks) <= max_chars_per_line:
        return -1
    best_k, best_score = -1, float("inf")
    for k in range(1, n):
        l1 = _cap_join_len(toks, 0, k)
        l2 = _cap_join_len(toks, k, n)
        orphan = 45.0 if (n >= 4 and (k == 1 or k == n - 1)) else 0.0
        ling = _cap_boundary_cost(toks[k - 1], toks[k], k > 1)
        pyramid = (l1 - l2 - 4) * 1.3 if l1 > l2 + 4 else 0.0
        overflow = max(0, l1 - max_chars_per_line - 3) * 3.0 + max(0, l2 - max_chars_per_line - 3) * 3.0
        score = abs(l1 - l2) * 1.1 + pyramid + overflow + orphan + ling * 0.65
        if score < best_score:
            best_score, best_k = score, k
    return best_k


def preview_caption_pages(
    words: list[dict[str, Any]],
    *,
    combine_ms: float = 3200.0,
    max_words_per_page: int = 9,
    max_chars_per_line: int = 24,
    max_lines: int = 2,
    pause_break_s: float = 0.28,
) -> dict[str, Any]:
    """Mirror SyncedCaptions.tsx v15.3 balanced DP + Netflix Vietnamese segmentation for preflight visibility."""
    tokens: list[dict[str, Any]] = []
    for w in words or []:
        if not isinstance(w, dict):
            continue
        txt = str(w.get("word") or "").strip()
        if not txt:
            continue
        s_ms = max(0.0, float(w.get("start", 0.0) or 0.0) * 1000.0)
        e_ms = max(s_ms + 40.0, float(w.get("end", 0.0) or 0.0) * 1000.0)
        tokens.append({
            "text": txt,
            "from_ms": s_ms,
            "to_ms": e_ms,
            "speaker": w.get("speaker"),
            "segment_index": w.get("segmentIndex", w.get("segment_index")),
        })
    if not tokens:
        return {"page_count": 0, "max_cps": 0.0, "pages": []}

    max_chars_page = max(16, max_chars_per_line * max(1, max_lines))
    max_w = max(2, max_words_per_page)
    pause_ms = max(100.0, pause_break_s * 1000.0)

    sentences: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for tok in tokens:
        if cur:
            prev = cur[-1]
            gap = float(tok["from_ms"]) - float(prev["to_ms"])
            spk_chg = tok["speaker"] != prev["speaker"]
            seg_chg = (
                tok["segment_index"] is not None
                and prev["segment_index"] is not None
                and tok["segment_index"] != prev["segment_index"]
            )
            if spk_chg or seg_chg or gap >= pause_ms:
                sentences.append(cur)
                cur = []
        cur.append(tok)
        if _CAP_TERMINAL_RE.search(str(tok["text"])):
            sentences.append(cur)
            cur = []
    if cur:
        sentences.append(cur)

    chunks: list[list[dict[str, Any]]] = []
    for sent in sentences:
        n = len(sent)
        t_chars = _cap_join_len(sent)
        t_span = float(sent[-1]["to_ms"]) - float(sent[0]["from_ms"])
        if n <= max_w and t_chars <= max_chars_page and t_span <= combine_ms:
            chunks.append(sent)
            continue
        target_p = max(
            2,
            (n + max_w - 1) // max_w,
            (t_chars + max_chars_page - 1) // max_chars_page,
            int((t_span + max(800.0, combine_ms) - 1) // max(800.0, combine_ms)),
        )
        ideal_w = n / float(target_p)
        ideal_c = t_chars / float(target_p)
        dp = [float("inf")] * (n + 1)
        prev_idx = [-1] * (n + 1)
        dp[0] = 0.0
        for end in range(1, n + 1):
            for start in range(max(0, end - max_w - 2), end):
                if dp[start] == float("inf"):
                    continue
                wc = end - start
                ch = _cap_join_len(sent, start, end)
                sp = float(sent[end - 1]["to_ms"]) - float(sent[start]["from_ms"])
                if wc > max_w + 1:
                    continue
                if ch > max_chars_page + 6 and wc > 1:
                    continue
                if sp > combine_ms * 1.25 and wc > 2:
                    continue
                cost = dp[start] + ((wc - ideal_w) ** 2) * 4.0 + (((ch - ideal_c) / 6.0) ** 2) * 3.0
                if wc == 1:
                    cost += 95.0
                elif wc == 2 and n >= 6:
                    cost += 35.0
                if wc > max_w:
                    cost += 28.0
                if ch > max_chars_page:
                    cost += (ch - max_chars_page) * 4.5
                if sp > combine_ms:
                    cost += ((sp - combine_ms) / 250.0) * 8.0
                if end < n:
                    cost += _cap_boundary_cost(sent[end - 1], sent[end], end > 1)
                if cost < dp[end]:
                    dp[end], prev_idx[end] = cost, start
        if dp[n] == float("inf"):
            for i in range(0, n, max_w):
                chunks.append(sent[i : i + max_w])
        else:
            part_list: list[list[dict[str, Any]]] = []
            c_idx = n
            while c_idx > 0:
                s_idx = prev_idx[c_idx]
                if s_idx < 0 or s_idx >= c_idx:
                    break
                part_list.append(sent[s_idx:c_idx])
                c_idx = s_idx
            part_list.reverse()
            chunks.extend(part_list)

    formatted: list[str] = []
    max_cps = 0.0
    for ch in chunks:
        if not ch:
            continue
        bk = _cap_choose_line_break(ch, max_chars_per_line, max_lines)
        if 0 < bk < len(ch):
            txt_fmt = (
                " ".join(str(t["text"]) for t in ch[:bk])
                + " / "
                + " ".join(str(t["text"]) for t in ch[bk:])
            )
        else:
            txt_fmt = " ".join(str(t["text"]) for t in ch)
        s_sec = float(ch[0]["from_ms"]) / 1000.0
        e_sec = float(ch[-1]["to_ms"]) / 1000.0
        dur = max(0.25, e_sec - s_sec)
        cps = len(txt_fmt.replace(" / ", " ")) / dur
        max_cps = max(max_cps, cps)
        formatted.append(f"[{s_sec:.1f}-{e_sec:.1f}s] {txt_fmt}")

    return {
        "page_count": len(formatted),
        "max_cps": round(max_cps, 1),
        "pages": formatted[:45],
    }


def _extract_scenes(storyboard: dict[str, Any]) -> list[dict[str, Any]]:
    scenes = storyboard.get("scenes")
    return [s for s in scenes if isinstance(s, dict)] if isinstance(scenes, list) else []


def lint_script(
    storyboard: dict[str, Any],
    research_text: str = "",
    choreography: dict[str, Any] | None = None,
    script_md: str = "",
    asset_manifest: dict[str, Any] | None = None,
    actual_audio_s: float = 0.0,
) -> dict[str, Any]:
    """Gate 1 Intent-Aware Script & Blueprint Advisory Lint (reads script.md + storyboard + manifest, never blocks)."""
    scenes = _extract_scenes(storyboard)
    exceptions = storyboard.get("intentional_exceptions") or {}
    errors: list[str] = []
    warnings: list[str] = []

    if not scenes and not str(script_md or "").strip():
        return {
            "passed": False,
            "errors": ["storyboard.scenes and script.md are both empty"],
            "warnings": [],
            "metrics": {},
        }

    full_narration_parts: list[str] = []
    total_duration_s = 0.0
    max_cps = 0.0

    for idx, scene in enumerate(scenes, start=1):
        dur = float(scene.get("duration_s", 0.0) or 0.0)
        total_duration_s += max(0.0, dur)
        audio = scene.get("audio") or {}
        visual = scene.get("visual") or {}
        narration = str(audio.get("narration") or audio.get("text") or "").strip()
        on_screen = str(visual.get("on_screen_text") or "").strip()
        if narration:
            full_narration_parts.append(narration)
        if dur > 0 and on_screen:
            cps = len(on_screen) / dur
            max_cps = max(max_cps, cps)

    full_text = " ".join(full_narration_parts)
    lower = full_text.lower()

    for phrase in SLOP_PHRASES:
        if phrase in lower:
            errors.append(f"AI-slop phrase detected: '{phrase}'.")

    if CONTRAST_SLOP_RE.search(full_text):
        errors.append(
            "Structural cliché contrast detected ('không chỉ là X, mà còn là Y' / 'not just X, it's Y')."
        )

    if full_text and FLOURISH_ENDING_RE.search(full_text.strip()):
        errors.append(
            "Flourish cliché ending detected. End with a concrete takeaway or sharp loop."
        )

    word_count = len(full_text.split())
    wpm = (word_count / (total_duration_s / 60.0)) if total_duration_s > 0 else 0.0

    director_advisories = evaluate_director_script_advisories(
        storyboard, research_text=research_text, choreography=choreography
    )

    # v15.0 Intent-Aware script.md & Asset Quality Audit (genre-flexible, zero hard bans)
    script_text = str(script_md or "").strip()
    script_lower = script_text.lower()
    is_silent_or_music = bool(
        exceptions.get("intentional_silence")
        or re.search(
            r"\b(no voice|voice-?free|silent|music_lead|music video|visual art|không lời|không thoại)\b",
            script_lower,
        )
    )
    script_words = len(script_text.split()) if script_text else 0
    # Count planned visual beats/shots in script.md (never counts raw asset files so pure-3D/SVG/Canvas stay unpenalized)
    beat_markers = (
        re.findall(
            r"(?im)(?:\[(?:a\d+(?:\.\d+)?|b\d+|s\d+|shot\s*\d+|beat\s*\d+)\]|^\s*(?:#{2,4}\s*)?(?:beat|shot|cảnh|nhịp)\s*\d+\b|^\s*\|\s*(?:\[?[abs]\d+(?:\.\d+)?\]?|\d{1,2}:\d{2}))",
            script_text,
        )
        if script_text
        else []
    )
    planned_beat_count = len(beat_markers)
    low_res_referenced: list[str] = []
    asset_mix: dict[str, int] = {"images": 0, "videos": 0, "models_3d": 0, "audio": 0, "svgs": 0}
    if isinstance(asset_manifest, dict):
        assets_map = asset_manifest.get("assets") if isinstance(asset_manifest.get("assets"), dict) else asset_manifest
        ref_blob = f"{script_text}\n{json.dumps(storyboard, ensure_ascii=False)}"
        for akey, ainfo in (assets_map or {}).items():
            if not isinstance(ainfo, dict):
                continue
            akind = str(ainfo.get("kind") or "").lower()
            if akind == "image":
                asset_mix["images"] += 1
            elif akind == "video":
                asset_mix["videos"] += 1
            elif akind == "model_3d":
                asset_mix["models_3d"] += 1
            elif akind == "audio":
                asset_mix["audio"] += 1
            elif akind == "svg":
                asset_mix["svgs"] += 1
            if not ainfo.get("low_res_warning"):
                continue
            fname = str(ainfo.get("filename") or akey)
            if fname in ref_blob or str(akey) in ref_blob:
                low_res_referenced.append(
                    f"{fname} ({ainfo.get('width', '?')}x{ainfo.get('height', '?')})"
                )
    if low_res_referenced:
        director_advisories.append(
            f"Low-resolution asset(s) flagged (`low_res_warning`): {', '.join(low_res_referenced[:5])}. "
            "Prefer >=720p/1080p HD assets or frame inside a clean editorial plate instead of full-screen upscaling."
        )

    # Extract spoken lines directly from script.md for Continuous Master projects (advisory-only mirror before TTS)
    spoken_lines_md: list[str] = []
    if script_text:
        for line in script_text.splitlines():
            m_sp = re.match(
                r"^\s*[-*>]?\s*\*{0,2}(?:Speech|Lời thoại|Thoại|VO|Voiceover|Narration)\*{0,2}\s*:\s*(.+)$",
                line,
                re.IGNORECASE,
            )
            if m_sp:
                cleaned_line = re.sub(r"\[(?:SPEED|PAUSE|SILENCE\s+DROP)[^\]]*\]", " ", m_sp.group(1), flags=re.IGNORECASE)
                cleaned_line = re.sub(r"[*_`\"“”]+", " ", cleaned_line).strip()
                if cleaned_line:
                    spoken_lines_md.append(cleaned_line)
    spoken_md_text = " ".join(spoken_lines_md).strip()
    spoken_md_words = len(spoken_md_text.split()) if spoken_md_text else 0
    is_vi_text = bool(re.search(r"[ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]", (spoken_md_text or script_text).lower()))
    wps_est = 2.7 if is_vi_text else 2.4
    estimated_spoken_s = round(spoken_md_words / wps_est, 1) if spoken_md_words > 0 else 0.0

    # v16.3 Neutral Story Mirror ($0 passive telemetry — zero stylistic thresholds; silent on 0-speech MVs)
    spoken_sentences = (
        [s.strip() for s in re.split(r"[.!?…]+", spoken_md_text) if s.strip()]
        if spoken_md_text
        else []
    )
    avg_sentence_words = (
        round(sum(len(s.split()) for s in spoken_sentences) / len(spoken_sentences), 1)
        if spoken_sentences
        else 0.0
    )
    spoken_readthrough = spoken_md_text[:4000] if spoken_md_text else ""

    # Advisory-only AI-cliché check on script.md spoken text (when storyboard.scenes had no inline narration)
    if not full_text and spoken_md_text:
        sp_lower = spoken_md_text.lower()
        for phrase in SLOP_PHRASES:
            if phrase in sp_lower:
                director_advisories.append(f"AI-slop phrase in script.md spoken text: '{phrase}' (consider sharper concrete phrasing).")
        if CONTRAST_SLOP_RE.search(spoken_md_text):
            director_advisories.append("Cliché contrast pattern in script.md ('không chỉ là X mà còn là Y' / 'not just X, it's Y').")
        if FLOURISH_ENDING_RE.search(spoken_md_text.strip()):
            director_advisories.append("Flourish cliché ending in script.md—consider a sharper concrete image or callback.")
    # v16.4 Neutral script.md mirror: keep only factual/technical checks (no Shorts beat-cadence or forced transition rules)
    if script_text:
        has_spoken_section = bool(
            re.search(
                r"(lời thoại|narration|spoken|voiceover|vo:|speech:|\[pause|script)",
                script_lower,
            )
            and script_words >= 45
        )
        if not is_silent_or_music and total_duration_s >= 15.0 and not has_spoken_section and word_count < 15:
            director_advisories.append(
                "script.md appears to lack a full spoken script (words/pauses/delivery cues). "
                "Write complete spoken lines before TTS, or declare silent/music-led intent."
            )

    out: dict[str, Any] = {
        "passed": True,
        "errors": [],
        "warnings": errors + warnings,
        "metrics": {
            "scene_count": len(scenes),
            "duration_s": round(total_duration_s, 2),
            "actual_audio_s": round(max(0.0, float(actual_audio_s or 0.0)), 2),
            "word_count": word_count,
            "script_md_words": script_words,
            "spoken_md_words": spoken_md_words,
            "estimated_spoken_s": estimated_spoken_s,
            "avg_sentence_words": avg_sentence_words,
            "planned_beat_count": planned_beat_count,
            "asset_mix": asset_mix,
            "low_res_assets_referenced": low_res_referenced,
            "wpm": round(wpm, 1),
            "max_cps": round(max_cps, 1),
        },
    }
    if spoken_readthrough:
        out["spoken_readthrough"] = spoken_readthrough
    if director_advisories:
        out["director_advisories"] = director_advisories
    return out


def _extract_salient_numbers(text: str) -> list[str]:
    """Normalize salient numbers (years, multi-digit quantities, percentages, or unit-tagged values)."""
    pat = re.compile(
        r"\b(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*(%|ms|s|m|km|cm|mm|kg|g|gb|mb|tb|x|đ|usd|\$|tỷ|triệu|nghìn|ngàn|năm|giây|phút|giờ|ngày|lần|°c|c)?\b",
        re.IGNORECASE,
    )
    out: list[str] = []
    seen: set[str] = set()
    for num_raw, unit_raw in pat.findall(str(text or "")):
        # Strip thousand separators (e.g. 1,400 or 8.000) while preserving decimal values (e.g. 13,5 -> 13.5).
        cleaned = num_raw
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+", cleaned):
            cleaned = cleaned.replace(",", "")
        elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", cleaned):
            cleaned = cleaned.replace(".", "")
        else:
            cleaned = cleaned.replace(",", ".")
        is_salient = bool(unit_raw) or ("." in cleaned) or (len(cleaned) >= 2)
        if not is_salient:
            continue
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def evaluate_director_script_advisories(
    storyboard: dict[str, Any],
    research_text: str = "",
    choreography: dict[str, Any] | None = None,
) -> list[str]:
    """Non-blocking Gate 1 advisories checking universal screenwriting & visual directing grammar."""
    scenes = _extract_scenes(storyboard)
    ex = storyboard.get("intentional_exceptions") or {}
    advisories: list[str] = []
    if not scenes:
        return advisories

    # 1. Flat emotional intensity arc
    intensities: list[float] = []
    for sc in scenes:
        val = sc.get("intensity")
        if isinstance(val, (int, float)):
            intensities.append(float(val))
    if not intensities and isinstance(storyboard.get("intensity_arc"), list):
        intensities = [float(v) for v in storyboard["intensity_arc"] if isinstance(v, (int, float))]
    if len(intensities) >= 4 and (max(intensities) - min(intensities)) < 2.0 and not ex.get("intentional_flat_tone"):
        advisories.append(
            f"Flat intensity arc ({min(intensities):.1f}..{max(intensities):.1f}, spread < 2.0). "
            "Alternate valleys (2-4) and peaks (8-10) for Contrast/Affinity dynamics "
            "(or waive with intentional_exceptions.intentional_flat_tone=true)."
        )

    # 2. Monotonous shot_scale (3+ consecutive identical scales)
    if not ex.get("intentional_static_scale"):
        run_scale = ""
        run_len = 0
        for sc in scenes:
            raw_scale = str(sc.get("shot_scale") or (sc.get("visual") or {}).get("shot_scale") or "").strip().upper()
            if not raw_scale:
                run_scale = ""
                run_len = 0
                continue
            if raw_scale == run_scale:
                run_len += 1
                if run_len == 3:
                    advisories.append(
                        f"Monotonous shot_scale '{raw_scale}' held 3+ consecutive beats. "
                        "Vary ECU/CU/MCU/MS/WIDE/CUTAWAY purposefully (or waive with intentional_static_scale=true)."
                    )
                    break
            else:
                run_scale = raw_scale
                run_len = 1

    # 3. Unbridged Eye-Trace leap >= 3.2 cells
    if not ex.get("intentional_eye_jump"):
        grid_size = "6x6" if str(storyboard.get("grid_size") or "") == "6x6" else "4x4"
        for i in range(1, len(scenes)):
            prev_to = str(scenes[i - 1].get("eye_trace_to") or "").strip()
            cur_from = str(scenes[i].get("eye_trace_from") or "").strip()
            bridge = str(scenes[i].get("continuity_bridge") or scenes[i - 1].get("continuity_bridge") or "").strip()
            if prev_to and cur_from and not bridge:
                dist = director_xray.grid_cell_distance(prev_to, cur_from, grid_size=grid_size)
                if dist is not None and dist >= 3.2:
                    advisories.append(
                        f"Unbridged Eye-Trace leap ({prev_to}->{cur_from}, dist={dist}) entering "
                        f"{scenes[i].get('id', f'scene_{i + 1}')}. Add continuity_bridge or align gaze exit/entry."
                    )
                    break

    # 4. Redundant literalism (on_screen_text repeats >=75% of >=8-word narration)
    if not ex.get("verbatim_text") and not ex.get("kinetic_lyrics"):
        for idx, sc in enumerate(scenes, start=1):
            audio = sc.get("audio") or {}
            visual = sc.get("visual") or {}
            narr = str(audio.get("narration") or audio.get("text") or "").strip()
            ost = str(visual.get("on_screen_text") or "").strip()
            if not narr or not ost:
                continue
            narr_toks = [t for t in re.findall(r"\w+", narr.lower()) if len(t) >= 2]
            ost_toks = [t for t in re.findall(r"\w+", ost.lower()) if len(t) >= 2]
            if len(narr_toks) >= 8 and len(ost_toks) >= 5:
                overlap = len(set(narr_toks) & set(ost_toks)) / float(len(set(narr_toks)))
                if overlap >= 0.75:
                    sid = str(sc.get("id", f"scene_{idx:02d}"))
                    advisories.append(
                        f"{sid}: redundant literalism ({overlap * 100:.0f}% word overlap between narration & on_screen_text). "
                        "Use Dual-Track A/V 'Third Meaning' (or waive with verbatim_text/kinetic_lyrics=true)."
                    )
                    break

    # 5. Fact cross-check against research.md (non-blocking; waived via fictional_or_creative=true)
    if research_text and research_text.strip() and not ex.get("fictional_or_creative"):
        script_chunks: list[str] = []
        for sc in scenes:
            au = sc.get("audio") or {}
            vi = sc.get("visual") or {}
            script_chunks.append(str(au.get("narration") or au.get("text") or ""))
            script_chunks.append(str(vi.get("on_screen_text") or ""))
        script_nums = _extract_salient_numbers(" ".join(script_chunks))
        research_nums = set(_extract_salient_numbers(research_text))
        # Also include raw 4-digit years and plain numeric strings from research text.
        research_plain = {re.sub(r"[,.]", "", m) for m in re.findall(r"\d+(?:[.,]\d+)?", research_text)}
        unverified = [
            n for n in script_nums if n not in research_nums and re.sub(r"\.", "", n) not in research_plain
        ][:4]
        if len(unverified) >= 2:
            advisories.append(
                f"Fact cross-check: {len(unverified)} script number(s) not found in research.md ({', '.join(unverified)}). "
                "Verify against primary sources (or waive with intentional_exceptions.fictional_or_creative=true)."
            )
        has_url = bool(re.search(r"https?://", research_text))
        has_iso_date = bool(re.search(r"\b20\d{2}-\d{2}-\d{2}\b", research_text))
        if not has_url and not has_iso_date:
            advisories.append(
                "research.md is missing source URL(s) and ISO as_of_date (YYYY-MM-DD). "
                "Record freshness date and primary citations (or waive with fictional_or_creative=true)."
            )

    # 6. Choreography unresolved anchors check (purely technical, zero pacing/style bias)
    if isinstance(choreography, dict):
        c_beats = choreography.get("beats") if isinstance(choreography.get("beats"), list) else []
        if c_beats:
            unres = choreography.get("unresolved_anchors")
            if isinstance(unres, list) and unres:
                advisories.append(
                    f"choreography.json has {len(unres)} unresolved anchor(s): {'; '.join(str(x) for x in unres[:3])}."
                )

    return advisories


def _parse_ebur128(stderr: str) -> tuple[float | None, float | None]:
    lufs_match = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", stderr)
    peak_match = re.findall(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS", stderr)
    lufs = float(lufs_match[-1]) if lufs_match else None
    peak = float(peak_match[-1]) if peak_match else None
    return lufs, peak


def _check_faststart(video_path: Path) -> bool:
    """Check if MP4 'moov' atom appears before 'mdat' atom (faststart)."""
    data = video_path.read_bytes()[: min(video_path.stat().st_size, 512_000)]
    moov_idx = data.find(b"moov")
    mdat_idx = data.find(b"mdat")
    if moov_idx == -1:
        return False
    return mdat_idx == -1 or moov_idx < mdat_idx


def wcag_contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    """Compute WCAG 2.1 contrast ratio between two sRGB 0..255 colors."""

    def _rel_lum(rgb: tuple[int, int, int]) -> float:
        chans = []
        for c in rgb:
            v = max(0.0, min(1.0, c / 255.0))
            chans.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
        return 0.2126 * chans[0] + 0.7152 * chans[1] + 0.0722 * chans[2]

    l1, l2 = _rel_lum(rgb1), _rel_lum(rgb2)
    bright, dark = (l1, l2) if l1 >= l2 else (l2, l1)
    return round((bright + 0.05) / (dark + 0.05), 2)


def detect_dead_motion_optical_flow(
    video_path: Path, max_dead_run_s: float = 3.5, flow_thresh: float = 0.08
) -> dict[str, Any]:
    """Sample 2 FPS / 160px frames with OpenCV Farneback optical flow to spot static runs."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"skipped": True, "reason": "opencv not installed"}

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"skipped": True, "reason": "cannot open video"}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    step = max(1, int(round(fps / 2.0)))
    prev_gray = None
    dead_run = 0.0
    max_dead = 0.0
    sampled = 0
    idx = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        if idx % step == 0:
            h, w = frame.shape[:2]
            nw = 160
            nh = max(2, int(round(h * nw / max(1, w))))
            gray = cv2.cvtColor(cv2.resize(frame, (nw, nh)), cv2.COLOR_BGR2GRAY)
            if prev_gray is not None:
                flow = cv2.calcOpticalFlowFarneback(prev_gray, gray, None, 0.5, 2, 11, 2, 5, 1.1, 0)
                mag = float(np.mean(np.sqrt(flow[..., 0] ** 2 + flow[..., 1] ** 2)))
                if mag < flow_thresh:
                    dead_run += 0.5
                    max_dead = max(max_dead, dead_run)
                else:
                    dead_run = 0.0
                sampled += 1
            prev_gray = gray
        idx += 1
    cap.release()
    return {
        "skipped": False,
        "pairs_sampled": sampled,
        "max_dead_run_s": round(max_dead, 2),
        "dead_motion_ok": max_dead <= max_dead_run_s,
    }


def measure_subtitle_band_contrast(
    video_path: Path, safe_zone: str = "universal_9x16"
) -> dict[str, Any]:
    """Measure WCAG AA contrast (>=4.5:1) of the subtitle band against white/dark text."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"skipped": True, "reason": "opencv not installed"}

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"skipped": True, "reason": "cannot open video"}
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    sz = SAFE_ZONES.get(safe_zone, SAFE_ZONES["universal_9x16"])
    ratios: list[float] = []
    for i in range(3):
        if total > 0:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (i + 0.5) / 3))
        ret, frame = cap.read()
        if not ret:
            continue
        h, w = frame.shape[:2]
        y_bottom = max(1, int(h * (1.0 - sz["bottom"] / sz["height"])))
        y_top = max(0, y_bottom - max(12, int(h * 0.08)))
        x0 = int(w * sz["left"] / sz["width"])
        x1 = max(x0 + 4, int(w * (1.0 - sz["right"] / sz["width"])))
        band = frame[y_top:y_bottom, x0:x1]
        if band.size == 0:
            continue
        b, g, r = [int(v) for v in np.mean(band.reshape(-1, 3), axis=0)]
        best = max(
            wcag_contrast_ratio((r, g, b), (255, 255, 255)),
            wcag_contrast_ratio((r, g, b), (15, 18, 26)),
        )
        ratios.append(best)
    cap.release()
    min_ratio = min(ratios) if ratios else None
    return {
        "skipped": False,
        "min_contrast_ratio": min_ratio,
        "wcag_aa_ok": (min_ratio >= 4.5) if min_ratio is not None else True,
    }


def evaluate_audio_balance(
    mix_telemetry: dict[str, Any] | None, exceptions: dict[str, Any] | None = None
) -> tuple[bool, dict[str, Any] | None]:
    """Flag dialogue+music mixes where music sits < 12 dB under narration unless waived."""
    if not isinstance(mix_telemetry, dict) or not mix_telemetry:
        return True, None
    has_dialogue = bool(mix_telemetry.get("has_dialogue"))
    has_music = bool(mix_telemetry.get("has_music"))
    mode = str(mix_telemetry.get("music_balance_mode") or "underscore").lower()
    if has_dialogue and has_music and mode != "music_lead":
        gap = mix_telemetry.get("dialogue_to_music_gap_db")
        waived = bool((exceptions or {}).get("music_loud_intentional"))
        ok = (gap is None) or (float(gap) >= 12.0) or waived
        return ok, mix_telemetry
    return True, mix_telemetry


def evaluate_sound_design_advisory(
    mix_telemetry: dict[str, Any] | None,
    duration_s: float,
    exceptions: dict[str, Any] | None = None,
) -> str | None:
    """Return a non-blocking advisory when a >=15s narrated video has zero SFX and zero clip ambience."""
    if not isinstance(mix_telemetry, dict) or not mix_telemetry:
        return None
    if bool((exceptions or {}).get("minimal_audio")):
        return None
    if float(duration_s or 0.0) < 15.0:
        return None
    if not bool(mix_telemetry.get("has_dialogue")):
        return None
    sfx_count = int(mix_telemetry.get("sfx_count") or 0)
    amb_count = int(mix_telemetry.get("clip_ambient_count") or 0)
    sb_count = int(mix_telemetry.get("clip_soundbite_count") or 0)
    if sfx_count == 0 and amb_count == 0 and sb_count == 0:
        return (
            "Sound design advisory: narrated video >= 15s has 0 SFX cues and 0 ambient clip tracks. "
            "Add motivated micro-SFX via assemble_and_master(sfx_events=[...]) or clip_audio.mode='ambient' "
            "(or waive with intentional_exceptions.minimal_audio=true)."
        )
    return None


def detect_visual_stagnation(
    video_path: Path,
    window_s: float = 8.0,
    sim_threshold: float = 0.90,
    max_stagnant_run_s: float = 9.5,
) -> dict[str, Any]:
    """Sample 1 FPS structural similarity over an 8s sliding window to flag stagnant layouts."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"skipped": True, "reason": "opencv not installed"}

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return {"skipped": True, "reason": "cannot open video"}
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    step = max(1, int(round(fps)))
    win = max(2, int(round(window_s)))
    sigs: list[tuple[Any, Any, Any]] = []
    idx = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        if idx % step == 0:
            h, w = frame.shape[:2]
            nw = 120
            nh = max(2, int(round(h * nw / max(1, w))))
            small = cv2.resize(frame, (nw, nh))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
            edges = cv2.GaussianBlur(cv2.Canny(small, 60, 150).astype(np.float32), (3, 3), 0)
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            h_hist = cv2.calcHist([hsv], [0], None, [16], [0, 180])
            v_hist = cv2.calcHist([hsv], [2], None, [16], [0, 256])
            hist = np.concatenate([h_hist, v_hist]).flatten().astype(np.float32)
            hist_sum = float(np.sum(hist))
            if hist_sum > 1e-6:
                hist /= hist_sum
            sigs.append((gray, edges, hist))
        idx += 1
    cap.release()

    n = len(sigs)
    if n < win + 2:
        return {
            "skipped": False,
            "frames_sampled": n,
            "max_stagnant_run_s": 0.0,
            "stagnant_spans": [],
            "visual_stagnation_ok": True,
        }

    def _corr(a: Any, b: Any) -> float:
        am = a - float(np.mean(a))
        bm = b - float(np.mean(b))
        den = float(np.linalg.norm(am) * np.linalg.norm(bm))
        if den < 1e-6:
            return 1.0 if float(np.mean(np.abs(a - b))) < 2.0 else 0.0
        return max(0.0, min(1.0, float(np.sum(am * bm) / den)))

    stagnant_spans: list[dict[str, float]] = []
    run_len = 0
    run_start_t = 0
    max_span = 0.0
    for t in range(win, n):
        g1, e1, h1 = sigs[t - win]
        g2, e2, h2 = sigs[t]
        sim = 0.50 * _corr(g1, g2) + 0.30 * _corr(e1, e2) + 0.20 * _corr(h1, h2)
        if sim >= sim_threshold:
            if run_len == 0:
                run_start_t = t - win
            run_len += 1
            span = float(run_len + win)
            max_span = max(max_span, span)
        else:
            if run_len > 0:
                span = float(run_len + win)
                if span > max_stagnant_run_s:
                    stagnant_spans.append(
                        {"start_s": float(run_start_t), "end_s": float(t - 1), "duration_s": round(span, 1)}
                    )
                run_len = 0
    if run_len > 0:
        span = float(run_len + win)
        if span > max_stagnant_run_s:
            stagnant_spans.append(
                {"start_s": float(run_start_t), "end_s": float(n - 1), "duration_s": round(span, 1)}
            )

    return {
        "skipped": False,
        "frames_sampled": n,
        "max_stagnant_run_s": round(max_span, 1),
        "stagnant_spans": stagnant_spans,
        "visual_stagnation_ok": len(stagnant_spans) == 0,
    }


def evaluate_editing_rhythm_advisory(
    storyboard: dict[str, Any] | None,
    duration_s: float,
    exceptions: dict[str, Any] | None = None,
) -> str | None:
    """Return a non-blocking advisory when a >=25s film looks like 5+ disconnected hard-cut >=5.5s slides."""
    if not isinstance(storyboard, dict) or not storyboard:
        return None
    if float(duration_s or 0.0) < 25.0:
        return None
    ex = exceptions or {}
    if ex.get("intentional_slow_cuts") or ex.get("intentional_long_take") or ex.get("intentional_minimal"):
        return None
    scenes = _extract_scenes(storyboard)
    if len(scenes) < 5:
        return None
    long_scenes = sum(1 for sc in scenes if float(sc.get("duration_s", 0.0) or 0.0) >= 5.5)
    has_any_transition = any(
        bool(sc.get("transition") or (sc.get("visual") or {}).get("transition"))
        for sc in scenes[1:]
    )
    if not has_any_transition and (long_scenes / len(scenes)) >= 0.8:
        return (
            f"Editing rhythm advisory: {len(scenes)} hard-cut scenes with {long_scenes}/{len(scenes)} lasting >=5.5s. "
            "Prefer 1 Continuous Master Composition or 2–3 Continuous Acts with 2–4s visual beat shifts / motivated transitions "
            "(or waive with intentional_exceptions.intentional_slow_cuts=true)."
        )
    return None


def run_ffmpeg_audit(
    video_path: Path,
    delivery_profile: str = "social_9x16",
    exceptions: dict[str, Any] | None = None,
    safe_zone: str = "universal_9x16",
    mix_telemetry: dict[str, Any] | None = None,
    storyboard: dict[str, Any] | None = None,
    beats_json: Path | None = None,
    words_json: Path | None = None,
    design_tokens: dict[str, Any] | None = None,
    target_lufs: float | None = None,
) -> dict[str, Any]:
    """Single-Pass FFmpeg Code Audit + ffprobe delivery spec verification."""
    exceptions = exceptions or {}
    profile = DELIVERY_PROFILES.get(delivery_profile, DELIVERY_PROFILES["social_9x16"])
    if not video_path.exists():
        return {"passed": False, "error": f"Video not found: {video_path}"}

    probe_proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,bit_rate:stream=codec_type,codec_name,width,height,r_frame_rate",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    probe = json.loads(probe_proc.stdout)
    streams = probe.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), {})
    duration_s = float(probe.get("format", {}).get("duration", 0.0) or 0.0)

    fc = (
        "[0:a]ebur128=peak=true[a_out];"
        "[0:v]blackdetect=d=0.5:pix_th=0.10,freezedetect=n=-60dB:d=2.0[v_out]"
    )
    if a_stream:
        cmd = [
            "ffmpeg",
            "-nostats",
            "-i",
            str(video_path),
            "-filter_complex",
            fc,
            "-map",
            "[a_out]",
            "-map",
            "[v_out]",
            "-f",
            "null",
            "-",
        ]
    else:
        cmd = [
            "ffmpeg",
            "-nostats",
            "-i",
            str(video_path),
            "-vf",
            "blackdetect=d=0.5:pix_th=0.10,freezedetect=n=-60dB:d=2.0",
            "-f",
            "null",
            "-",
        ]
    audit_proc = subprocess.run(cmd, capture_output=True, text=True)
    stderr = audit_proc.stderr

    lufs, true_peak = _parse_ebur128(stderr)
    black_hits = re.findall(r"black_start:", stderr)
    freeze_hits = re.findall(r"freeze_start:", stderr)
    faststart_ok = _check_faststart(video_path)
    codec_ok = v_stream.get("codec_name") == "h264"

    if mix_telemetry is None:
        tel_path = video_path.parent / "qc_reports" / "mix_telemetry.json"
        if tel_path.exists():
            try:
                loaded_tel = json.loads(tel_path.read_text(encoding="utf-8"))
                if isinstance(loaded_tel, dict):
                    mix_telemetry = loaded_tel
            except Exception:
                mix_telemetry = None

    eff_target_lufs = target_lufs
    if eff_target_lufs is None and isinstance(mix_telemetry, dict) and mix_telemetry.get("target_lufs") is not None:
        try:
            eff_target_lufs = float(mix_telemetry["target_lufs"])
        except (TypeError, ValueError):
            eff_target_lufs = None
    if eff_target_lufs is not None:
        lufs_min = float(eff_target_lufs) - 1.5
        lufs_max = float(eff_target_lufs) + 1.5
    else:
        lufs_min = float(profile["lufs_min"])
        lufs_max = float(profile["lufs_max"])
    lufs_ok = lufs is not None and lufs_min <= lufs <= lufs_max
    peak_ok = true_peak is not None and true_peak <= profile["true_peak_max"]
    black_ok = len(black_hits) == 0 or bool(exceptions.get("intentional_black_pause"))
    freeze_ok = len(freeze_hits) == 0 or bool(exceptions.get("intentional_still"))
    delivery_spec_ok = faststart_ok and codec_ok

    motion = detect_dead_motion_optical_flow(video_path)
    stagnation = detect_visual_stagnation(video_path)
    contrast = measure_subtitle_band_contrast(video_path, safe_zone=safe_zone)
    dead_motion_ok = (
        bool(motion.get("dead_motion_ok", True))
        or bool(motion.get("skipped"))
        or bool(exceptions.get("intentional_still"))
    )
    visual_stagnation_ok = (
        bool(stagnation.get("visual_stagnation_ok", True))
        or bool(stagnation.get("skipped"))
        or bool(exceptions.get("intentional_long_take"))
        or bool(exceptions.get("intentional_still"))
    )

    audio_balance_ok, balance_info = evaluate_audio_balance(mix_telemetry, exceptions)
    advisories: list[str] = []
    xray_video = director_xray.analyze_video_motion_and_av_sync(
        video_path,
        beats_json=beats_json,
        words_json=words_json,
    )
    if (
        not xray_video.get("skipped")
        and int(xray_video.get("jitter_spikes") or 0) >= 6
        and float(xray_video.get("motion_smoothness_score") or 100.0) < 45.0
        and not exceptions.get("intentional_handheld")
    ):
        advisories.append(
            f"Motion jitter advisory: {xray_video['jitter_spikes']} jitter spikes "
            f"(smoothness={xray_video['motion_smoothness_score']}/100). "
            "Prefer CINEMA_EASING/evaluateSmoothCamera/CameraRig3D (or waive with intentional_handheld=true)."
        )

    hard_checks = {
        "delivery_spec_ok": delivery_spec_ok,
        "duration_ok": duration_s > 0.0,
        "lufs_ok": lufs_ok or (not a_stream),
        "peak_ok": peak_ok or (not a_stream),
    }
    advisory_checks = {
        "black_ok": black_ok,
        "freeze_ok": freeze_ok,
        "dead_motion_ok": dead_motion_ok,
        "visual_stagnation_ok": visual_stagnation_ok,
        "wcag_aa_ok": bool(contrast.get("wcag_aa_ok", True)),
        "audio_balance_ok": audio_balance_ok,
    }
    passed = all(hard_checks.values())
    out: dict[str, Any] = {
        "passed": passed,
        "delivery_profile": delivery_profile,
        "duration_s": round(duration_s, 3),
        "video_codec": v_stream.get("codec_name"),
        "resolution": f"{v_stream.get('width')}x{v_stream.get('height')}",
        "integrated_lufs": lufs,
        "true_peak_dbtp": true_peak,
        "black_frames": len(black_hits),
        "freeze_frames": len(freeze_hits),
        "faststart_ok": faststart_ok,
        "delivery_spec_ok": delivery_spec_ok,
        "motion": motion,
        "visual_stagnation": stagnation,
        "subtitle_contrast": contrast,
        "hard_checks": hard_checks,
        "advisory_metrics": advisory_checks,
        "checks": {
            "lufs_ok": lufs_ok,
            "peak_ok": peak_ok,
            "black_ok": black_ok,
            "freeze_ok": freeze_ok,
            "delivery_spec_ok": delivery_spec_ok,
            "dead_motion_ok": dead_motion_ok,
            "visual_stagnation_ok": visual_stagnation_ok,
            "wcag_aa_ok": bool(contrast.get("wcag_aa_ok", True)),
            "audio_balance_ok": audio_balance_ok,
        },
    }
    if balance_info is not None:
        out["audio_balance"] = balance_info
    if not xray_video.get("skipped"):
        out["director_xray"] = xray_video
    if advisories:
        out["advisories"] = advisories
    return out


def _compress_to_jpeg_b64(img: Any, max_bytes: int = 440_000) -> tuple[bytes, str]:
    quality = 82
    while quality >= 40:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
        raw = buf.getvalue()
        if len(raw) <= max_bytes:
            return raw, base64.b64encode(raw).decode("ascii")
        quality -= 10
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=35, optimize=True)
    raw = buf.getvalue()
    return raw, base64.b64encode(raw).decode("ascii")


def generate_contact_sheet(
    video_path: Path,
    out_jpg: Path,
    safe_zone: str = "universal_9x16",
    cols: int = 3,
    rows: int = 2,
) -> tuple[Path, str]:
    """Extract evenly spaced frames into a JPEG contact sheet with Safe Zone overlay."""
    from PIL import Image, ImageDraw

    probe = json.loads(
        subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    dur = max(0.5, float(probe["format"]["duration"]))
    count = cols * rows
    tmp_dir = out_jpg.parent / "_sheet_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tiles = []
    sz = SAFE_ZONES.get(safe_zone, SAFE_ZONES["universal_9x16"])
    sz_w = max(1, int(sz["width"]))
    sz_h = max(1, int(sz["height"]))
    if sz_w > sz_h:
        tw = 320
        th = max(120, int(round(tw * sz_h / sz_w)))
    else:
        tw = 270
        th = max(120, int(round(tw * sz_h / sz_w)))
    tw -= tw % 2
    th -= th % 2

    for i in range(count):
        t = dur * (i + 0.5) / count
        frame_path = tmp_dir / f"f_{i}.png"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{t:.3f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-vf",
                f"scale={tw}:{th}",
                str(frame_path),
            ],
            capture_output=True,
            check=True,
        )
        im = Image.open(frame_path).convert("RGB")
        draw = ImageDraw.Draw(im)
        sx, sy = tw / sz["width"], th / sz["height"]
        draw.rectangle(
            [
                sz["left"] * sx,
                sz["top"] * sy,
                (sz["width"] - sz["right"]) * sx,
                (sz["height"] - sz["bottom"]) * sy,
            ],
            outline=(255, 64, 64),
            width=2,
        )
        draw.text((8, 8), f"{t:.2f}s", fill=(255, 255, 0))
        tiles.append(im)

    sheet = Image.new("RGB", (tw * cols, th * rows), (16, 18, 24))
    for i, im in enumerate(tiles):
        sheet.paste(im, ((i % cols) * tw, (i // cols) * th))

    raw, b64 = _compress_to_jpeg_b64(sheet)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw)
    try:
        tile_paths = [tmp_dir / f"f_{i}.png" for i in range(count) if (tmp_dir / f"f_{i}.png").exists()]
        tile_labels = [f"{dur * (i + 0.5) / count:.1f}s" for i in range(len(tile_paths))]
        dt_obj = None
        dt_file = out_jpg.parent.parent / "design_tokens.json"
        if dt_file.exists():
            dt_obj = json.loads(dt_file.read_text(encoding="utf-8"))
        fx = director_xray.analyze_frames_batch(
            tile_paths, tile_labels, design_tokens=dt_obj, safe_zone=safe_zone
        )
        if not fx.get("skipped"):
            (out_jpg.parent / "contact_sheet_xray.json").write_text(
                json.dumps(fx["summary"], ensure_ascii=False, indent=2), encoding="utf-8"
            )
    except Exception:
        pass
    for f in tmp_dir.glob("*.png"):
        f.unlink(missing_ok=True)
    tmp_dir.rmdir()
    return out_jpg, b64


def generate_audio_chart(
    media_path: Path, out_jpg: Path, audit_metrics: dict[str, Any]
) -> tuple[Path, str]:
    """Render waveform + loudness diagnostic chart PNG/JPEG (<= 300 KB)."""
    import numpy as np
    from PIL import Image, ImageDraw

    wav_tmp = out_jpg.with_suffix(".tmp.wav")
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(media_path),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "wav",
            str(wav_tmp),
        ],
        capture_output=True,
        check=True,
    )
    import soundfile as sf

    samples, _ = sf.read(str(wav_tmp), dtype="float32")
    wav_tmp.unlink(missing_ok=True)

    w, h = 960, 260
    img = Image.new("RGB", (w, h), (15, 18, 26))
    draw = ImageDraw.Draw(img)
    mid = h // 2
    draw.line([(0, mid), (w, mid)], fill=(60, 72, 92), width=1)
    if len(samples) > 0:
        buckets = np.array_split(samples, w - 40)
        for x, chunk in enumerate(buckets):
            peak = float(np.max(np.abs(chunk))) if len(chunk) else 0.0
            amp = int(peak * (h * 0.40))
            draw.line([(20 + x, mid - amp), (20 + x, mid + amp)], fill=(59, 130, 246), width=1)

    lufs = audit_metrics.get("integrated_lufs")
    tp = audit_metrics.get("true_peak_dbtp")
    draw.text((20, 12), f"Audio Diagnostic | LUFS: {lufs} | TP: {tp} dBTP", fill=(230, 238, 250))

    raw, b64 = _compress_to_jpeg_b64(img, max_bytes=300_000)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    out_jpg.write_bytes(raw)
    return out_jpg, b64
