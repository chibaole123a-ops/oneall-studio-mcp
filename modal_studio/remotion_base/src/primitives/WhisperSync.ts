export interface WordTimestamp {
  word: string;
  start: number;
  end: number;
  prob?: number;
}

export function getActiveWordIndex(
  words: WordTimestamp[],
  frame: number,
  fps: number,
): number {
  const t = frame / Math.max(1, fps);
  for (let i = 0; i < words.length; i += 1) {
    if (t >= words[i].start && t <= words[i].end) {
      return i;
    }
  }
  for (let i = words.length - 1; i >= 0; i -= 1) {
    if (t > words[i].end) return i;
  }
  return -1;
}

export function getCaptionChunk(
  words: WordTimestamp[],
  frame: number,
  fps: number,
  maxWords = 5,
): { chunk: WordTimestamp[]; activeGlobalIndex: number; chunkStartIndex: number } {
  if (!words.length) {
    return { chunk: [], activeGlobalIndex: -1, chunkStartIndex: 0 };
  }
  const active = getActiveWordIndex(words, frame, fps);
  const safeActive = Math.max(0, active);
  const size = Math.max(1, maxWords);
  const chunkStart = Math.floor(safeActive / size) * size;
  return {
    chunk: words.slice(chunkStart, chunkStart + size),
    activeGlobalIndex: active,
    chunkStartIndex: chunkStart,
  };
}
