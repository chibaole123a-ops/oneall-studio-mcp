import React, { useMemo } from "react";
import { AbsoluteFill, interpolate, useCurrentFrame, useVideoConfig } from "remotion";
import { SAFE_ZONE_MARGINS, type SafeZonePreset } from "./SafeZone";
import type { WordTimestamp } from "./WhisperSync";

export type CaptionVariant = "editorial" | "cinema" | "kinetic";
export type CaptionMode = "broadcast" | "karaoke";

export interface SyncedCaptionsProps {
  words: ReadonlyArray<WordTimestamp>;
  /** Optional director-authored manual caption pages (each string is one page; use '\n' for explicit 2-line split). */
  customPages?: ReadonlyArray<string>;
  timeOffsetS?: number;
  /** Optional platform safe-zone preset (auto-sets bottom/side margins so captions clear TikTok/Reels/Shorts UI). */
  safeZone?: SafeZonePreset;
  /** Clean typography preset ('editorial' | 'cinema' | 'kinetic'); explicit color/font props always override. */
  variant?: CaptionVariant;
  /**
   * Subtitle rendering discipline:
   * - 'broadcast' (default for 'editorial' & 'cinema'): rock-solid static text block per Netflix TTSG & BBC guidelines (zero distracting word-karaoke flashing).
   * - 'karaoke' (default for 'kinetic'): live per-word color highlight for short-form social pacing.
   */
  mode?: CaptionMode;
  /** Maximum time span (ms) of a single subtitle page (default 3200ms; breaks earlier on punctuation/pauses). */
  combineMs?: number;
  /** Maximum words per subtitle page (default 9 for clean balanced 2-line broadcast readability). */
  maxWordsPerPage?: number;
  /** Target max characters per line before computing a balanced 2-line break (default 24). */
  maxCharsPerLine?: number;
  /** Maximum lines per subtitle page (1 or 2, default 2). */
  maxLines?: number;
  /** Speech pause gap (seconds) that forces a clean new subtitle page (default 0.30s). */
  pauseBreakS?: number;
  /** Respect sentence/clause punctuation (. ? ! … , ; :) and linguistic cohesion (default true). */
  respectPunctuation?: boolean;
  fontFamily?: string;
  fontSize?: number;
  /** Constant font weight locked across active & inactive words to guarantee 0.0px horizontal jitter (default 600). */
  fontWeight?: number;
  color?: string;
  activeColor?: string;
  mutedColor?: string;
  backgroundColor?: string;
  textShadow?: string;
  paddingBottom?: number;
  paddingHorizontal?: number;
  maxWidth?: number | string;
  align?: "left" | "center" | "right";
  fadeInFrames?: number;
  containerStyle?: React.CSSProperties;
  wordStyle?: React.CSSProperties;
}

interface CaptionToken {
  text: string;
  fromMs: number;
  toMs: number;
  speaker?: string;
  segmentIndex?: number;
}

interface CaptionPage {
  startMs: number;
  endMs: number;
  tokens: CaptionToken[];
  /** Explicit index inside tokens before which a balanced line break (<br />) is inserted, or -1 for 1 line. */
  breakIndex: number;
}

const TERMINAL_PUNCT_RE = /[.!?…]["”’')\]]*$/;
const CLAUSE_PUNCT_RE = /[,;:—–]["”’')\]]*$/;

// Vietnamese & English words that should NOT dangle alone at the end of a caption line or page (Netflix Timed Text rules)
const NO_BREAK_AFTER_WORDS = new Set([
  // Vietnamese numbers, quantifiers & classifiers
  "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín", "mười", "trăm", "nghìn", "ngàn", "triệu", "tỷ",
  "số", "chiếc", "cái", "con", "người", "cuộn", "hộp", "bình", "tấm", "bức", "bộ", "mảng", "hạt", "tia", "cuộc",
  "những", "các", "mọi", "mỗi", "từng", "cả", "mấy", "vài", "nhiều", "ít",
  // Auxiliaries, negations, aspect markers & adverbs
  "không", "chưa", "đã", "đang", "sẽ", "vừa", "vẫn", "chỉ", "rất", "quá", "khá", "lại", "cũng", "còn", "sắp", "phải", "cần", "bị", "được", "là", "có",
  // Prepositions & conjunctions that open the following phrase
  "của", "và", "nhưng", "hoặc", "hay", "mà", "vì", "nên", "khi", "để", "nếu", "dù", "tuy", "như",
  "trong", "trên", "dưới", "giữa", "trước", "sau", "ngoài", "với", "cho", "từ", "đến", "tới", "về", "tại", "theo", "bằng", "sang", "qua",
  // Frequent Vietnamese compound-word heads commonly split by naive choppers
  "an", "tử", "hướng", "thành", "thất", "hành", "phi", "đổ", "chỉ", "dự", "nghịch", "băng", "ống", "túi", "bìa", "kỹ", "điểm", "ngôi", "nhân", "trái", "mặt", "thái",
  // English articles/prepositions/conjunctions
  "a", "an", "the", "of", "in", "on", "at", "to", "for", "with", "from", "by", "and", "or", "but", "not", "no",
]);

const PREFER_BREAK_BEFORE_WORDS = new Set([
  "và", "nhưng", "hoặc", "mà", "vì", "nên", "khi", "để", "nếu", "dù", "tuy",
  "trong", "trên", "dưới", "giữa", "trước", "sau", "với", "cho", "từ", "đến", "tới", "tại",
  "and", "but", "or", "because", "when", "while", "with", "from", "into",
]);

function normalizeTokenBase(raw: string): string {
  return raw
    .trim()
    .replace(/^["“‘'(\[]+|["”’')\].,!?;:…—–-]+$/g, "")
    .toLowerCase();
}

function isCapitalizedProperToken(raw: string): boolean {
  const cleaned = raw.trim().replace(/^["“‘'(\[]+/, "");
  if (!cleaned) return false;
  const first = cleaned[0];
  return first !== first.toLowerCase() && first === first.toUpperCase();
}

function isNumericToken(raw: string): boolean {
  return /^\d+(?:[.,]\d+)?$/.test(raw.trim().replace(/[.,!?;:…—–]+$/, ""));
}

/**
 * Compute linguistic penalty (positive = bad split, negative = ideal split) for breaking
 * between `prev` and `next` inside the same sentence/clause.
 */
function boundarySplitCost(prev: CaptionToken, next: CaptionToken, isInteriorIndex: boolean): number {
  let cost = 0;
  if (TERMINAL_PUNCT_RE.test(prev.text)) return -120;
  if (CLAUSE_PUNCT_RE.test(prev.text)) cost -= 42;

  const gapMs = next.fromMs - prev.toMs;
  if (gapMs >= 160) cost -= 26;
  else if (gapMs >= 100) cost -= 14;

  const prevNorm = normalizeTokenBase(prev.text);
  const nextNorm = normalizeTokenBase(next.text);

  if (NO_BREAK_AFTER_WORDS.has(prevNorm)) {
    cost += 55;
  }
  if (PREFER_BREAK_BEFORE_WORDS.has(nextNorm)) {
    cost -= 18;
  }
  // Never split proper names or unit pairs ("Ed | Smylie", "Apollo | 13", "Thái Bình | Dương", "số | 2")
  if (isInteriorIndex && isCapitalizedProperToken(prev.text) && (isCapitalizedProperToken(next.text) || isNumericToken(next.text))) {
    cost += 60;
  }
  if (isNumericToken(prev.text) && nextNorm.length <= 5) {
    cost += 45;
  }
  return cost;
}

function joinLength(tokens: CaptionToken[], start = 0, end = tokens.length): number {
  let len = 0;
  for (let i = start; i < end; i += 1) {
    if (i > start) len += 1;
    len += tokens[i].text.length;
  }
  return len;
}

function chooseBalancedLineBreak(tokens: CaptionToken[], maxCharsPerLine: number, maxLines: number): number {
  const n = tokens.length;
  if (maxLines < 2 || n < 2) return -1;
  const totalLen = joinLength(tokens);
  if (totalLen <= maxCharsPerLine) return -1;

  let bestK = -1;
  let bestScore = Number.POSITIVE_INFINITY;

  for (let k = 1; k <= n - 1; k += 1) {
    const l1 = joinLength(tokens, 0, k);
    const l2 = joinLength(tokens, k, n);
    // Avoid 1-word orphan on either line whenever a 2+ word split exists
    const orphanPenalty = n >= 4 && (k === 1 || k === n - 1) ? 45 : 0;
    const lingCost = boundarySplitCost(tokens[k - 1], tokens[k], k > 1);
    // Netflix bottom-heavy pyramid preference (line 1 slightly shorter or equal to line 2)
    const pyramidPenalty = l1 > l2 + 4 ? (l1 - l2 - 4) * 1.3 : 0;
    const overflowPenalty =
      Math.max(0, l1 - maxCharsPerLine - 3) * 3.0 + Math.max(0, l2 - maxCharsPerLine - 3) * 3.0;
    const balanceCost = Math.abs(l1 - l2) * 1.1;
    const score = balanceCost + pyramidPenalty + overflowPenalty + orphanPenalty + lingCost * 0.65;
    if (score < bestScore) {
      bestScore = score;
      bestK = k;
    }
  }
  return bestK;
}

/**
 * Balanced Dynamic-Programming page partitioner for a single continuous sentence/utterance.
 * Replaces greedy 8-word chopping so a 13-word sentence splits smoothly into ~7 + 6 at natural Vietnamese clause edges.
 */
function partitionSentenceBalanced(
  sent: CaptionToken[],
  opts: {
    combineMs: number;
    maxWordsPerPage: number;
    maxCharsPerPage: number;
    maxCharsPerLine: number;
    maxLines: number;
  },
): CaptionToken[][] {
  const n = sent.length;
  if (n === 0) return [];
  const totalChars = joinLength(sent);
  const totalSpan = sent[n - 1].toMs - sent[0].fromMs;
  if (n <= opts.maxWordsPerPage && totalChars <= opts.maxCharsPerPage && totalSpan <= opts.combineMs) {
    return [sent];
  }

  const targetPages = Math.max(
    2,
    Math.ceil(n / opts.maxWordsPerPage),
    Math.ceil(totalChars / opts.maxCharsPerPage),
    Math.ceil(totalSpan / Math.max(800, opts.combineMs)),
  );
  const idealWords = n / targetPages;
  const idealChars = totalChars / targetPages;

  const dp = new Array<number>(n + 1).fill(Number.POSITIVE_INFINITY);
  const prevIdx = new Array<number>(n + 1).fill(-1);
  dp[0] = 0;

  for (let end = 1; end <= n; end += 1) {
    const minStart = Math.max(0, end - opts.maxWordsPerPage - 2);
    for (let start = minStart; start < end; start += 1) {
      if (!Number.isFinite(dp[start])) continue;
      const wCount = end - start;
      const chars = joinLength(sent, start, end);
      const spanMs = sent[end - 1].toMs - sent[start].fromMs;
      // Allow +1 word / +4 chars slack only if strictly needed to avoid splitting a compound word
      if (wCount > opts.maxWordsPerPage + 1) continue;
      if (chars > opts.maxCharsPerPage + 6 && wCount > 1) continue;
      if (spanMs > opts.combineMs * 1.25 && wCount > 2) continue;

      let cost = dp[start];
      // Encourage even balanced chunks across the sentence
      cost += Math.pow(wCount - idealWords, 2) * 4.0;
      cost += Math.pow((chars - idealChars) / 6.0, 2) * 3.0;
      // Penalize tiny 1-2 word stub pages
      if (wCount === 1) cost += 95;
      else if (wCount === 2 && n >= 6) cost += 35;
      // Soft penalty if exceeding nominal limits slightly
      if (wCount > opts.maxWordsPerPage) cost += 28;
      if (chars > opts.maxCharsPerPage) cost += (chars - opts.maxCharsPerPage) * 4.5;
      if (spanMs > opts.combineMs) cost += ((spanMs - opts.combineMs) / 250) * 8.0;

      // Linguistic boundary cost right at `end` (except end of sentence)
      if (end < n) {
        cost += boundarySplitCost(sent[end - 1], sent[end], end > 1);
      }
      if (cost < dp[end]) {
        dp[end] = cost;
        prevIdx[end] = start;
      }
    }
  }

  // Fallback if constraints were unusually tight
  if (!Number.isFinite(dp[n])) {
    const out: CaptionToken[][] = [];
    for (let i = 0; i < n; i += opts.maxWordsPerPage) {
      out.push(sent.slice(i, i + opts.maxWordsPerPage));
    }
    return out;
  }

  const chunks: CaptionToken[][] = [];
  let cursor = n;
  while (cursor > 0) {
    const start = prevIdx[cursor];
    if (start < 0 || start >= cursor) break;
    chunks.push(sent.slice(start, cursor));
    cursor = start;
  }
  chunks.reverse();
  return chunks;
}

function mergeStandalonePunctuationTokens(rawTokens: string[]): string[] {
  const merged: string[] = [];
  for (const raw of rawTokens) {
    const tok = raw.trim();
    if (!tok) continue;
    const isPunctOnly = !/[\p{L}\p{N}]/u.test(tok);
    if (isPunctOnly && merged.length > 0) {
      merged[merged.length - 1] =
        tok === "—" || tok === "–" || tok === "-" || tok === "/"
          ? `${merged[merged.length - 1]} ${tok}`
          : `${merged[merged.length - 1]}${tok}`;
    } else if (!isPunctOnly) {
      merged.push(tok);
    }
  }
  return merged;
}

function buildCustomCaptionPages(
  words: ReadonlyArray<WordTimestamp>,
  customPages: ReadonlyArray<string>,
  maxCharsPerLine: number,
  maxLines: number,
): CaptionPage[] {
  const flatTokens: CaptionToken[] = [];
  for (const w of words || []) {
    const txt = String(w?.word ?? "").trim();
    if (!txt) continue;
    const isPunctOnly = !/[\p{L}\p{N}]/u.test(txt);
    if (isPunctOnly && flatTokens.length > 0) {
      const prev = flatTokens[flatTokens.length - 1];
      prev.text =
        txt === "—" || txt === "–" || txt === "-" || txt === "/"
          ? `${prev.text} ${txt}`
          : `${prev.text}${txt}`;
      prev.toMs = Math.max(prev.toMs, Number(w.end) * 1000);
      continue;
    }
    const raw = w as unknown as Record<string, unknown>;
    const startMs = Math.max(0, Number(w.start) * 1000);
    const endMs = Math.max(startMs + 40, Number(w.end) * 1000);
    flatTokens.push({
      text: txt,
      fromMs: startMs,
      toMs: endMs,
      speaker: typeof raw.speaker === "string" ? raw.speaker : undefined,
      segmentIndex: typeof raw.segmentIndex === "number" ? raw.segmentIndex : undefined,
    });
  }
  if (flatTokens.length === 0) return [];

  const pages: CaptionPage[] = [];
  let cursor = 0;
  for (const rawPage of customPages) {
    const lines = String(rawPage || "")
      .split("\n")
      .map((l) => l.trim())
      .filter(Boolean);
    if (lines.length === 0) continue;
    const lineWords = lines.map((l) => mergeStandalonePunctuationTokens(l.split(/\s+/).filter(Boolean)));
    const totalW = lineWords.reduce((acc, arr) => acc + arr.length, 0);
    if (totalW === 0 || cursor >= flatTokens.length) continue;

    const slice = flatTokens.slice(cursor, Math.min(flatTokens.length, cursor + totalW));
    cursor += slice.length;
    if (slice.length === 0) continue;

    const explicitBreak =
      lineWords.length >= 2 && lineWords[0].length < slice.length
        ? lineWords[0].length
        : chooseBalancedLineBreak(slice, maxCharsPerLine, maxLines);

    pages.push({
      startMs: slice[0].fromMs,
      endMs: slice[slice.length - 1].toMs,
      tokens: slice,
      breakIndex: explicitBreak,
    });
  }
  return pages;
}

function buildBalancedCaptionPages(
  words: ReadonlyArray<WordTimestamp>,
  opts: {
    combineMs: number;
    maxWordsPerPage: number;
    maxCharsPerLine: number;
    maxLines: number;
    pauseBreakS: number;
    respectPunctuation: boolean;
  },
): CaptionPage[] {
  const tokens: CaptionToken[] = [];
  for (const w of words || []) {
    const txt = String(w?.word ?? "").trim();
    if (!txt) continue;
    const isPunctOnly = !/[\p{L}\p{N}]/u.test(txt);
    if (isPunctOnly && tokens.length > 0) {
      const prev = tokens[tokens.length - 1];
      prev.text =
        txt === "—" || txt === "–" || txt === "-" || txt === "/"
          ? `${prev.text} ${txt}`
          : `${prev.text}${txt}`;
      prev.toMs = Math.max(prev.toMs, Number(w.end) * 1000);
      continue;
    }
    const raw = w as unknown as Record<string, unknown>;
    const startMs = Math.max(0, Number(w.start) * 1000);
    const endMs = Math.max(startMs + 40, Number(w.end) * 1000);
    tokens.push({
      text: txt,
      fromMs: startMs,
      toMs: endMs,
      speaker: typeof raw.speaker === "string" ? raw.speaker : undefined,
      segmentIndex: typeof raw.segmentIndex === "number" ? raw.segmentIndex : undefined,
    });
  }
  if (tokens.length === 0) return [];

  const maxCharsPerPage = Math.max(16, opts.maxCharsPerLine * Math.max(1, opts.maxLines));
  const maxWords = Math.max(2, opts.maxWordsPerPage);
  const pauseMs = Math.max(100, opts.pauseBreakS * 1000);

  // 1. Group tokens into natural sentences/utterances first (speaker, segment, pause, terminal punctuation)
  const sentences: CaptionToken[][] = [];
  let curSent: CaptionToken[] = [];
  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    if (curSent.length > 0) {
      const prev = curSent[curSent.length - 1];
      const gapMs = tok.fromMs - prev.toMs;
      const speakerChanged = tok.speaker !== prev.speaker;
      const segmentChanged =
        tok.segmentIndex !== undefined &&
        prev.segmentIndex !== undefined &&
        tok.segmentIndex !== prev.segmentIndex;
      if (speakerChanged || segmentChanged || gapMs >= pauseMs) {
        sentences.push(curSent);
        curSent = [];
      }
    }
    curSent.push(tok);
    if (opts.respectPunctuation && TERMINAL_PUNCT_RE.test(tok.text)) {
      sentences.push(curSent);
      curSent = [];
    }
  }
  if (curSent.length > 0) {
    sentences.push(curSent);
  }

  // 2. Partition each sentence with balanced Vietnamese/English linguistic DP
  const rawChunks: CaptionToken[][] = [];
  for (const sent of sentences) {
    const parts = partitionSentenceBalanced(sent, {
      combineMs: opts.combineMs,
      maxWordsPerPage: maxWords,
      maxCharsPerPage,
      maxCharsPerLine: opts.maxCharsPerLine,
      maxLines: opts.maxLines,
    });
    for (const part of parts) {
      if (part.length > 0) rawChunks.push(part);
    }
  }

  return rawChunks.map((ch) => ({
    startMs: ch[0].fromMs,
    endMs: ch[ch.length - 1].toMs,
    tokens: ch,
    breakIndex: chooseBalancedLineBreak(ch, opts.maxCharsPerLine, opts.maxLines),
  }));
}

/**
 * Broadcast-grade Remotion-native caption renderer (v15.3):
 * - Zero horizontal jitter: constant fontWeight across active/inactive words (color highlight only).
 * - Zero vertical bounce: reserves steady line-height box for maxLines.
 * - Balanced whole-sentence DP chunking following Netflix Timed Text Vietnamese rules (never chops compound words or proper names).
 * - Optional `customPages` prop for director-authored manual phrasing.
 */
export const SyncedCaptions: React.FC<SyncedCaptionsProps> = ({
  words,
  customPages,
  timeOffsetS = 0,
  safeZone,
  variant,
  mode,
  combineMs = 3200,
  maxWordsPerPage,
  maxCharsPerLine,
  maxLines = 2,
  pauseBreakS = 0.28,
  respectPunctuation = true,
  fontFamily,
  fontSize,
  fontWeight,
  color,
  activeColor,
  mutedColor,
  backgroundColor,
  textShadow,
  paddingBottom,
  paddingHorizontal,
  maxWidth = "92%",
  align = "center",
  fadeInFrames = 3,
  containerStyle,
  wordStyle,
}) => {
  const szMargin = safeZone ? SAFE_ZONE_MARGINS[safeZone] : undefined;
  const resolvedPaddingBottom = paddingBottom ?? (szMargin ? szMargin.bottom + 24 : 140);
  const resolvedPaddingHorizontal = paddingHorizontal ?? (szMargin ? Math.max(szMargin.left, szMargin.right) + 8 : 64);
  const resolvedFontFamily =
    fontFamily ?? (variant === "cinema" ? "Georgia, serif" : "sans-serif");
  const resolvedFontSize = fontSize ?? (variant === "kinetic" ? 48 : variant === "cinema" ? 40 : 42);
  const resolvedFontWeight = fontWeight ?? (variant === "kinetic" ? 700 : 600);
  const resolvedMode: CaptionMode = mode ?? (variant === "kinetic" ? "karaoke" : "broadcast");
  const resolvedColor = color ?? "#F8FAFC";
  const resolvedActiveColor =
    resolvedMode === "karaoke"
      ? (activeColor ?? (variant === "kinetic" ? "#FDE047" : "#FDE68A"))
      : resolvedColor;
  const resolvedMutedColor =
    resolvedMode === "karaoke"
      ? (mutedColor ?? (variant === "editorial" || variant === "cinema" ? "rgba(226, 232, 240, 0.84)" : undefined))
      : resolvedColor;
  const resolvedTextShadow =
    textShadow ??
    (variant
      ? "0 3px 18px rgba(2, 6, 23, 0.96), 0 1px 4px rgba(2, 6, 23, 0.96)"
      : undefined);
  const frame = useCurrentFrame();
  const { fps, width: compW, height: compH } = useVideoConfig();
  const isWidescreen = compW > compH;
  const effMaxCharsPerLine = maxCharsPerLine ?? (isWidescreen ? 42 : 24);
  const effMaxWordsPerPage = maxWordsPerPage ?? (isWidescreen ? 12 : 9);
  const nowMs = (frame / Math.max(1, fps) + timeOffsetS) * 1000;

  const pages = useMemo(
    () =>
      customPages && customPages.length > 0
        ? buildCustomCaptionPages(words, customPages, effMaxCharsPerLine, maxLines)
        : buildBalancedCaptionPages(words, {
            combineMs,
            maxWordsPerPage: effMaxWordsPerPage,
            maxCharsPerLine: effMaxCharsPerLine,
            maxLines,
            pauseBreakS,
            respectPunctuation,
          }),
    [words, customPages, combineMs, effMaxWordsPerPage, effMaxCharsPerLine, maxLines, pauseBreakS, respectPunctuation],
  );

  const activePage = useMemo(() => {
    // Netflix Timed Text standard: clean 2-frame resting gap between consecutive subtitle cues prevents flicker
    const minGapMs = Math.round((2 / Math.max(1, fps)) * 1000);
    for (let i = 0; i < pages.length; i += 1) {
      const page = pages[i];
      const next = pages[i + 1];
      const naturalHold = page.endMs + 220;
      const pageEnd = next
        ? Math.max(page.endMs, Math.min(next.startMs - minGapMs, naturalHold))
        : page.endMs + 300;
      if (nowMs >= page.startMs && nowMs < pageEnd) {
        return page;
      }
    }
    return null;
  }, [pages, nowMs, fps]);

  if (!activePage) return null;

  const pageAgeFrames = ((nowMs - activePage.startMs) / 1000) * fps;
  const opacity =
    fadeInFrames > 0
      ? interpolate(pageAgeFrames, [0, fadeInFrames], [0, 1], {
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
        })
      : 1;

  const justifyContent = align === "left" ? "flex-start" : align === "right" ? "flex-end" : "center";
  const lineHeightNum = 1.32;
  const stableMinHeight = Math.round(resolvedFontSize * lineHeightNum * Math.max(1, maxLines));

  const renderLine = (slice: CaptionToken[], baseIdx: number) => (
    <div key={baseIdx} style={{ whiteSpace: "nowrap" }}>
      {slice.map((tok, offset) => {
        const idx = baseIdx + offset;
        const isCurrent = nowMs >= tok.fromMs && nowMs < tok.toMs;
        const isSpoken = nowMs >= tok.toMs;
        const tokColor = isCurrent
          ? (resolvedActiveColor ?? resolvedColor)
          : isSpoken
            ? resolvedColor
            : (resolvedMutedColor ?? resolvedColor);
        return (
          <span
            key={`${tok.fromMs}_${idx}`}
            style={{
              color: tokColor,
              // Constant weight guarantees 0.0px horizontal jitter as words highlight
              fontWeight: resolvedFontWeight,
              ...wordStyle,
            }}
          >
            {offset > 0 ? ` ${tok.text}` : tok.text}
          </span>
        );
      })}
    </div>
  );

  const lines =
    activePage.breakIndex > 0 && activePage.breakIndex < activePage.tokens.length
      ? [
          { slice: activePage.tokens.slice(0, activePage.breakIndex), baseIdx: 0 },
          { slice: activePage.tokens.slice(activePage.breakIndex), baseIdx: activePage.breakIndex },
        ]
      : [{ slice: activePage.tokens, baseIdx: 0 }];

  return (
    <AbsoluteFill
      style={{
        pointerEvents: "none",
        justifyContent: "flex-end",
        alignItems: justifyContent,
        paddingBottom: resolvedPaddingBottom,
        paddingLeft: resolvedPaddingHorizontal,
        paddingRight: resolvedPaddingHorizontal,
      }}
    >
      <div
        style={{
          maxWidth,
          minHeight: stableMinHeight,
          display: "flex",
          flexDirection: "column",
          justifyContent: "flex-end",
          textAlign: align,
          fontFamily: resolvedFontFamily,
          fontSize: resolvedFontSize,
          fontWeight: resolvedFontWeight,
          lineHeight: lineHeightNum,
          color: resolvedColor,
          backgroundColor,
          textShadow: resolvedTextShadow,
          opacity,
          borderRadius: backgroundColor ? 10 : undefined,
          padding: backgroundColor ? "10px 18px" : undefined,
          ...containerStyle,
        }}
      >
        {lines.map(({ slice, baseIdx }) => renderLine(slice, baseIdx))}
      </div>
    </AbsoluteFill>
  );
};
