"""Generate lightweight static seed LUTs (.cube) and procedural SFX (.wav) using stdlib only."""

from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
LUTS_DIR = ROOT / "studio_seed" / "library" / "luts"
SFX_DIR = ROOT / "studio_seed" / "library" / "sfx"
SR = 48000


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def _write_cube(
    path: Path,
    title: str,
    transform: Callable[[float, float, float], tuple[float, float, float]],
    size: int = 17,
) -> None:
    lines = [
        f'TITLE "{title}"',
        f"LUT_3D_SIZE {size}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
    ]
    denom = float(size - 1)
    for b_i in range(size):
        b = b_i / denom
        for g_i in range(size):
            g = g_i / denom
            for r_i in range(size):
                r = r_i / denom
                nr, ng, nb = transform(r, g, b)
                lines.append(f"{_clamp01(nr):.6f} {_clamp01(ng):.6f} {_clamp01(nb):.6f}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _scurve(x: float, strength: float) -> float:
    return _clamp01(x + strength * (x - 0.5) * (1.0 - abs(2.0 * x - 1.0)))


def _teal_orange(r: float, g: float, b: float) -> tuple[float, float, float]:
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    shadow_w = (1.0 - luma) ** 1.4
    high_w = luma**1.2
    nr = _scurve(r + 0.07 * high_w - 0.05 * shadow_w, 0.28)
    ng = _scurve(g + 0.02 * high_w + 0.02 * shadow_w, 0.24)
    nb = _scurve(b - 0.06 * high_w + 0.08 * shadow_w, 0.22)
    return nr, ng, nb


def _warm_film_kodak(r: float, g: float, b: float) -> tuple[float, float, float]:
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    nr = 0.02 + _scurve(r * 1.03 + 0.02 * luma, 0.20) * 0.96
    ng = 0.015 + _scurve(g * 1.01, 0.18) * 0.955
    nb = 0.01 + _scurve(b * 0.95 - 0.02 * luma, 0.16) * 0.94
    return nr, ng, nb


def _clean_editorial(r: float, g: float, b: float) -> tuple[float, float, float]:
    nr = _scurve(r, 0.34)
    ng = _scurve(g, 0.34)
    nb = _scurve(b, 0.34)
    luma = 0.2126 * nr + 0.7152 * ng + 0.0722 * nb
    sat = 1.06
    return luma + (nr - luma) * sat, luma + (ng - luma) * sat, luma + (nb - luma) * sat


def _write_wav(path: Path, samples: list[float], sr: int = SR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = bytearray()
    for s in samples:
        clamped = max(-1.0, min(1.0, s))
        pcm.extend(struct.pack("<h", int(round(clamped * 32767.0))))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(pcm))


def _gen_sfx() -> None:
    rng = random.Random(2026)

    # whoosh (0.45s swept filtered noise)
    n = int(SR * 0.45)
    lp = 0.0
    whoosh: list[float] = []
    for i in range(n):
        t = i / n
        env = math.sin(math.pi * t) ** 1.3
        alpha = 0.03 + 0.30 * math.sin(math.pi * t)
        raw = rng.uniform(-1.0, 1.0)
        lp = lp + alpha * (raw - lp)
        whoosh.append(lp * env * 0.9)
    _write_wav(SFX_DIR / "whoosh.wav", whoosh)

    # pop (0.14s pitch-drop sine)
    n = int(SR * 0.14)
    phase = 0.0
    pop: list[float] = []
    for i in range(n):
        t = i / SR
        frac = i / n
        freq = 520.0 * (1.0 - frac) + 110.0 * frac
        phase += 2.0 * math.pi * freq / SR
        pop.append(math.sin(phase) * math.exp(-t * 26.0) * 0.65)
    _write_wav(SFX_DIR / "pop.wav", pop)

    # click (0.04s crisp transient)
    n = int(SR * 0.04)
    click: list[float] = []
    for i in range(n):
        t = i / SR
        click.append((math.sin(2.0 * math.pi * 2400.0 * t) * 0.5 + rng.uniform(-0.3, 0.3)) * math.exp(-t * 140.0))
    _write_wav(SFX_DIR / "click.wav", click)

    # riser (1.2s ascending harmonic swell + subtle noise)
    n = int(SR * 1.2)
    phase = 0.0
    riser: list[float] = []
    for i in range(n):
        frac = i / n
        freq = 120.0 * (2.0 ** (frac * 3.0))
        phase += 2.0 * math.pi * freq / SR
        env = (frac**1.8) * (1.0 if frac < 0.96 else (1.0 - frac) / 0.04)
        tone = math.sin(phase) * 0.4 + math.sin(phase * 1.5) * 0.18 + rng.uniform(-0.08, 0.08)
        riser.append(tone * env * 0.7)
    _write_wav(SFX_DIR / "riser.wav", riser)

    # sub_hit (0.7s low cinematic impact)
    n = int(SR * 0.7)
    phase = 0.0
    sub_hit: list[float] = []
    for i in range(n):
        t = i / SR
        freq = 36.0 + 95.0 * math.exp(-t * 10.0)
        phase += 2.0 * math.pi * freq / SR
        sub_hit.append(math.sin(phase) * math.exp(-t * 5.2) * 0.85)
    _write_wav(SFX_DIR / "sub_hit.wav", sub_hit)

    # room_tone (2.0s subtle low-passed ambient noise)
    n = int(SR * 2.0)
    lp = 0.0
    room: list[float] = []
    for _ in range(n):
        raw = rng.gauss(0.0, 0.008)
        lp = lp + 0.06 * (raw - lp)
        room.append(lp)
    _write_wav(SFX_DIR / "room_tone.wav", room)


def main() -> None:
    _write_cube(LUTS_DIR / "cinematic_teal_orange.cube", "OneAll Cinematic Teal Orange", _teal_orange)
    _write_cube(LUTS_DIR / "warm_film_kodak.cube", "OneAll Warm Film Kodak", _warm_film_kodak)
    _write_cube(LUTS_DIR / "clean_editorial_contrast.cube", "OneAll Clean Editorial Contrast", _clean_editorial)
    _gen_sfx()
    print(f"Generated {len(list(LUTS_DIR.glob('*.cube')))} LUTs in {LUTS_DIR}")
    print(f"Generated {len(list(SFX_DIR.glob('*.wav')))} SFX in {SFX_DIR}")


if __name__ == "__main__":
    main()
