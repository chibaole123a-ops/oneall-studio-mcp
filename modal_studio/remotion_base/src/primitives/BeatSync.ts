/** Return a 0..1 squared decay impulse right after any audio beat timestamp. */
export function getBeatPulse(timeSec: number, beats: number[], decaySec = 0.16): number {
  if (!Array.isArray(beats) || beats.length === 0 || decaySec <= 0) return 0;
  let impulse = 0;
  for (let i = 0; i < beats.length; i += 1) {
    const dt = timeSec - beats[i];
    if (dt >= 0 && dt <= decaySec) {
      const k = 1 - dt / decaySec;
      const sq = k * k;
      if (sq > impulse) impulse = sq;
    }
  }
  return impulse;
}

/** Snap an event timestamp to the closest beat if within maxSnapSec. */
export function snapToBeat(timeSec: number, beats: number[], maxSnapSec = 0.25): number {
  if (!Array.isArray(beats) || beats.length === 0) return timeSec;
  let best = beats[0];
  let bestDist = Math.abs(timeSec - best);
  for (let i = 1; i < beats.length; i += 1) {
    const d = Math.abs(timeSec - beats[i]);
    if (d < bestDist) {
      bestDist = d;
      best = beats[i];
    }
  }
  return bestDist <= maxSnapSec ? best : timeSec;
}

/** Clamped 0..1 progress helper for seamless multi-beat One-Shot compositions. */
export function getSectionProgress(
  frame: number,
  fps: number,
  startSec: number,
  endSec: number,
): number {
  const t = frame / Math.max(1, fps);
  const span = Math.max(1e-4, endSec - startSec);
  return Math.max(0, Math.min(1, (t - startSec) / span));
}
