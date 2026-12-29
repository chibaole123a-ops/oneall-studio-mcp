import React from "react";
import { useCurrentFrame, useVideoConfig } from "remotion";
import {
  TransitionSeries,
  linearTiming,
  springTiming,
  type TransitionPresentation,
  type TransitionPresentationComponentProps,
} from "@remotion/transitions";
import { filmFlashCut, irisMask, splitWipe, whipPan, zoomThrough } from "./Transitions";

export type ContinuityTransitionKind =
  | "none"
  | "fade"
  | "whip_left"
  | "whip_right"
  | "whip_up"
  | "whip_down"
  | "zoom_through"
  | "iris"
  | "split_wipe"
  | "film_flash";

export interface ContinuitySegment {
  id: string;
  /**
   * Net segment duration in frames (`ContinuityTrack` automatically pads incoming transition overlap).
   * Optional when `startFrame` / `startSec` is provided directly from Whisper `_cues.ts` (`atWord` / `segmentRange`).
   */
  durationInFrames?: number;
  /** Whisper-locked global start frame (e.g. `0`, `atWord("...").frameStart`, or `segmentRange(2).frameStart`). */
  startFrame?: number;
  /** Optional Whisper-locked global end frame (exclusive). */
  endFrame?: number;
  /** Whisper-locked start timestamp in seconds (converted via composition fps). */
  startSec?: number;
  /** Optional Whisper-locked end timestamp in seconds (exclusive). */
  endSec?: number;
  transitionIn?: ContinuityTransitionKind;
  transitionFrames?: number;
  transitionProps?: Record<string, unknown>;
  render: () => React.ReactNode;
}

export interface ContinuityTrackProps {
  segments: readonly ContinuitySegment[];
  overlay?: React.ReactNode;
  useSpring?: boolean;
  springConfig?: { damping?: number; stiffness?: number; mass?: number };
  style?: React.CSSProperties;
}

export interface GlobalTimelineContextValue {
  segmentStartFrame: number;
  segmentDurationFrames: number;
  segmentId: string;
  segmentIndex: number;
  leadOverlapFrames: number;
  tailOverlapFrames: number;
}

const GlobalTimelineContext = React.createContext<GlobalTimelineContextValue>({
  segmentStartFrame: 0,
  segmentDurationFrames: 0,
  segmentId: "root",
  segmentIndex: 0,
  leadOverlapFrames: 0,
  tailOverlapFrames: 0,
});

/**
 * Returns the exact global composition frame (0..totalFrames) anywhere in the tree,
 * even inside <ContinuityTrack> segments where Remotion resets useCurrentFrame() to 0.
 * Use this directly with atWord(), CUES, and CUE_BEATS_S for 0ms voice-visual-SFX lock.
 */
export function useGlobalFrame(): number {
  const localFrame = useCurrentFrame();
  const ctx = React.useContext(GlobalTimelineContext);
  return ctx.segmentStartFrame + localFrame;
}

export interface SegmentClock {
  globalFrame: number;
  localFrame: number;
  globalSec: number;
  localSec: number;
  segmentStartFrame: number;
  segmentDurationFrames: number;
  segmentId: string;
  segmentIndex: number;
  progress: number;
  isInTransition: boolean;
}

/**
 * Returns both global and segment-local clock coordinates plus transition state.
 */
export function useSegmentClock(): SegmentClock {
  const localFrame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const ctx = React.useContext(GlobalTimelineContext);
  const segDur = ctx.segmentDurationFrames > 0 ? ctx.segmentDurationFrames : durationInFrames;
  const globalFrame = ctx.segmentStartFrame + localFrame;
  const progress = Math.max(0, Math.min(1, localFrame / Math.max(1, segDur)));
  const inLead = ctx.leadOverlapFrames > 0 && localFrame < ctx.leadOverlapFrames;
  const inTail = ctx.tailOverlapFrames > 0 && localFrame >= Math.max(0, segDur - 1);
  return {
    globalFrame,
    localFrame,
    globalSec: globalFrame / Math.max(1, fps),
    localSec: localFrame / Math.max(1, fps),
    segmentStartFrame: ctx.segmentStartFrame,
    segmentDurationFrames: segDur,
    segmentId: ctx.segmentId,
    segmentIndex: ctx.segmentIndex,
    progress,
    isInTransition: inLead || inTail,
  };
}

const FadePresentationComponent: React.FC<
  TransitionPresentationComponentProps<Record<string, unknown>>
> = ({ children, presentationDirection, presentationProgress }) => {
  const p = Math.max(0, Math.min(1, presentationProgress));
  const opacity = presentationDirection === "exiting" ? 1 - p : p;
  return (
    <div style={{ position: "absolute", inset: 0, width: "100%", height: "100%", opacity }}>
      {children}
    </div>
  );
};

export function fadeTransition(): TransitionPresentation<Record<string, unknown>> {
  return { component: FadePresentationComponent, props: {} };
}

function wrapProbeAwareTransition<T extends Record<string, unknown>>(
  base: TransitionPresentation<T>,
): TransitionPresentation<T> {
  const Inner = base.component;
  const Wrapped: React.FC<TransitionPresentationComponentProps<T>> = (props) => {
    const p = props.presentationProgress;
    const inTransition = p > 0.02 && p < 0.98;
    return (
      <div
        data-in-transition={inTransition ? "true" : undefined}
        style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }}
      >
        <Inner {...props} />
      </div>
    );
  };
  return { component: Wrapped, props: base.props };
}

function buildPresentation(
  kind: ContinuityTransitionKind,
  extra?: Record<string, unknown>,
): TransitionPresentation<Record<string, unknown>> {
  const props = extra ?? {};
  switch (kind) {
    case "whip_left":
      return wrapProbeAwareTransition(whipPan({ direction: "left", ...props }));
    case "whip_right":
      return wrapProbeAwareTransition(whipPan({ direction: "right", ...props }));
    case "whip_up":
      return wrapProbeAwareTransition(whipPan({ direction: "up", ...props }));
    case "whip_down":
      return wrapProbeAwareTransition(whipPan({ direction: "down", ...props }));
    case "zoom_through":
      return wrapProbeAwareTransition(zoomThrough(props));
    case "iris":
      return wrapProbeAwareTransition(irisMask(props));
    case "split_wipe":
      return wrapProbeAwareTransition(splitWipe(props));
    case "film_flash":
      return wrapProbeAwareTransition(filmFlashCut(props));
    case "fade":
    default:
      return wrapProbeAwareTransition(fadeTransition());
  }
}

function clampTransitionFrames(raw?: number): number {
  const v = typeof raw === "number" && Number.isFinite(raw) ? Math.round(raw) : 14;
  return Math.max(1, Math.min(45, v));
}

function resolveExplicitFrame(
  frameVal: number | undefined,
  secVal: number | undefined,
  fps: number,
): number | null {
  if (typeof frameVal === "number" && Number.isFinite(frameVal)) {
    return Math.max(0, Math.round(frameVal));
  }
  if (typeof secVal === "number" && Number.isFinite(secVal)) {
    return Math.max(0, Math.round(secVal * Math.max(1, fps)));
  }
  return null;
}

/**
 * Resolves exact net segment durations from either explicit `durationInFrames`
 * or Whisper-anchored `startFrame`/`startSec`/`endFrame`/`endSec` without manual frame arithmetic.
 */
export function resolveContinuityNetDurations(
  segments: readonly ContinuitySegment[],
  fps = 30,
  totalDurationFrames?: number,
): number[] {
  const safeFps = Math.max(1, fps);
  const explicitStarts = segments.map((s) => resolveExplicitFrame(s.startFrame, s.startSec, safeFps));
  const explicitEnds = segments.map((s) => resolveExplicitFrame(s.endFrame, s.endSec, safeFps));

  const out: number[] = [];
  let running = 0;
  for (let i = 0; i < segments.length; i += 1) {
    const seg = segments[i];
    const startF = explicitStarts[i] !== null ? Math.max(running, explicitStarts[i]!) : running;
    let net: number;
    if (typeof seg.durationInFrames === "number" && Number.isFinite(seg.durationInFrames) && seg.durationInFrames > 0) {
      net = Math.max(1, Math.round(seg.durationInFrames));
    } else if (explicitEnds[i] !== null && explicitEnds[i]! > startF) {
      net = Math.max(1, explicitEnds[i]! - startF);
    } else if (i + 1 < segments.length && explicitStarts[i + 1] !== null && explicitStarts[i + 1]! > startF) {
      net = Math.max(1, explicitStarts[i + 1]! - startF);
    } else if (typeof totalDurationFrames === "number" && Number.isFinite(totalDurationFrames) && totalDurationFrames > startF) {
      net = Math.max(1, Math.round(totalDurationFrames) - startF);
    } else {
      net = Math.max(1, Math.round(safeFps * 3));
    }
    out.push(net);
    running = startF + net;
  }
  return out;
}

/**
 * Adds incoming transition overlap frames onto the outgoing segment so every
 * segment starts visually at its exact original global voice/Whisper cue frame.
 */
export function computeCompensatedDurations(
  segments: readonly ContinuitySegment[],
  fps = 30,
  totalDurationFrames?: number,
): number[] {
  const netDurs = resolveContinuityNetDurations(segments, fps, totalDurationFrames);
  return segments.map((_, i) => {
    const base = netDurs[i];
    const next = i + 1 < segments.length ? segments[i + 1] : undefined;
    if (!next || !next.transitionIn || next.transitionIn === "none") {
      return base;
    }
    return base + clampTransitionFrames(next.transitionFrames);
  });
}

/**
 * Overlapping NLE track wrapping @remotion/transitions <TransitionSeries>.
 * Automatically resolves Whisper-anchored `startFrame`/`startSec` segments, compensates transition overlaps,
 * marks active overlap frames for the DOM probe, and supports a persistent world-thread overlay.
 */
export const ContinuityTrack: React.FC<ContinuityTrackProps> = ({
  segments,
  overlay,
  useSpring = false,
  springConfig,
  style,
}) => {
  const { fps, durationInFrames: compTotalFrames } = useVideoConfig();
  const netDurs = resolveContinuityNetDurations(segments, fps, compTotalFrames);
  const durations = computeCompensatedDurations(segments, fps, compTotalFrames);
  const items: React.ReactNode[] = [];
  let runningGlobalStart = 0;

  for (let i = 0; i < segments.length; i += 1) {
    const seg = segments[i];
    const netDur = netDurs[i];
    const leadOverlap =
      i > 0 && seg.transitionIn && seg.transitionIn !== "none"
        ? clampTransitionFrames(seg.transitionFrames)
        : 0;
    const nextSeg = i + 1 < segments.length ? segments[i + 1] : undefined;
    const tailOverlap =
      nextSeg && nextSeg.transitionIn && nextSeg.transitionIn !== "none"
        ? clampTransitionFrames(nextSeg.transitionFrames)
        : 0;

    if (leadOverlap > 0 && seg.transitionIn && seg.transitionIn !== "none") {
      const timing = useSpring
        ? springTiming({
            durationInFrames: leadOverlap,
            config: {
              damping: springConfig?.damping ?? 18,
              stiffness: springConfig?.stiffness ?? 120,
              mass: springConfig?.mass ?? 0.9,
            },
          })
        : linearTiming({ durationInFrames: leadOverlap });
      items.push(
        <TransitionSeries.Transition
          key={`${seg.id}-tr`}
          presentation={buildPresentation(seg.transitionIn, seg.transitionProps)}
          timing={timing}
        />,
      );
    }
    const ctxVal: GlobalTimelineContextValue = {
      segmentStartFrame: runningGlobalStart,
      segmentDurationFrames: netDur,
      segmentId: seg.id,
      segmentIndex: i,
      leadOverlapFrames: leadOverlap,
      tailOverlapFrames: tailOverlap,
    };
    items.push(
      <TransitionSeries.Sequence key={seg.id} durationInFrames={durations[i]}>
        <GlobalTimelineContext.Provider value={ctxVal}>
          {seg.render()}
        </GlobalTimelineContext.Provider>
      </TransitionSeries.Sequence>,
    );
    runningGlobalStart += netDur;
  }

  return (
    <div style={{ position: "relative", width: "100%", height: "100%", ...style }}>
      <TransitionSeries>{items}</TransitionSeries>
      {overlay ? (
        <div
          data-oneall-ignore-probe="true"
          style={{ position: "absolute", inset: 0, pointerEvents: "none" }}
        >
          {overlay}
        </div>
      ) : null}
    </div>
  );
};
