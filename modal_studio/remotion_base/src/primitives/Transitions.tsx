import React from "react";
import { Easing } from "remotion";
import type { TransitionPresentation, TransitionPresentationComponentProps } from "@remotion/transitions";

const CINEMA_OUT = Easing.bezier(0.22, 1, 0.36, 1);

export type ZoomThroughProps = {
  [key: string]: unknown;
  focusX?: string | number;
  focusY?: string | number;
  zoomScale?: number;
};

const ZoomThroughComponent: React.FC<TransitionPresentationComponentProps<ZoomThroughProps>> = ({
  children,
  presentationDirection,
  presentationProgress,
  passedProps,
}) => {
  const focusX = typeof passedProps.focusX === "number" ? `${passedProps.focusX}px` : (passedProps.focusX ?? "50%");
  const focusY = typeof passedProps.focusY === "number" ? `${passedProps.focusY}px` : (passedProps.focusY ?? "50%");
  const zoomScale = passedProps.zoomScale ?? 2.2;
  const eased = CINEMA_OUT(Math.max(0, Math.min(1, presentationProgress)));
  const isExiting = presentationDirection === "exiting";
  const scale = isExiting
    ? 1 + eased * (zoomScale - 1)
    : 0.62 + eased * 0.38;
  const opacity = isExiting ? 1 - eased : eased;

  return (
    <div
      style={{
        position: "absolute",
        inset: 0,
        width: "100%",
        height: "100%",
        transform: `scale(${scale})`,
        transformOrigin: `${focusX} ${focusY}`,
        opacity,
      }}
    >
      {children}
    </div>
  );
};

export function zoomThrough(props: ZoomThroughProps = {}): TransitionPresentation<ZoomThroughProps> {
  return { component: ZoomThroughComponent, props };
}

export type WhipPanProps = {
  [key: string]: unknown;
  direction?: "left" | "right" | "up" | "down";
  distancePx?: number;
  blurPx?: number;
};

const WhipPanComponent: React.FC<TransitionPresentationComponentProps<WhipPanProps>> = ({
  children,
  presentationDirection,
  presentationProgress,
  passedProps,
}) => {
  const dir = passedProps.direction ?? "left";
  const dist = passedProps.distancePx ?? 1080;
  const maxBlur = passedProps.blurPx ?? 6;
  const eased = CINEMA_OUT(Math.max(0, Math.min(1, presentationProgress)));
  const isExiting = presentationDirection === "exiting";
  const t = isExiting ? eased : eased - 1;
  const blur = Math.sin(Math.PI * eased) * maxBlur;

  let tx = 0;
  let ty = 0;
  if (dir === "left") tx = -t * dist;
  else if (dir === "right") tx = t * dist;
  else if (dir === "up") ty = -t * dist;
  else ty = t * dist;

  return (
    <div
      style={{
        position: "absolute",
        inset: 0,
        width: "100%",
        height: "100%",
        transform: `translate3d(${tx}px, ${ty}px, 0)`,
        filter: blur > 0.25 ? `blur(${blur.toFixed(2)}px)` : undefined,
      }}
    >
      {children}
    </div>
  );
};

export function whipPan(props: WhipPanProps = {}): TransitionPresentation<WhipPanProps> {
  return { component: WhipPanComponent, props };
}

export type IrisMaskProps = {
  [key: string]: unknown;
  cx?: string | number;
  cy?: string | number;
};

const IrisMaskComponent: React.FC<TransitionPresentationComponentProps<IrisMaskProps>> = ({
  children,
  presentationDirection,
  presentationProgress,
  passedProps,
}) => {
  const cx = typeof passedProps.cx === "number" ? `${passedProps.cx}px` : (passedProps.cx ?? "50%");
  const cy = typeof passedProps.cy === "number" ? `${passedProps.cy}px` : (passedProps.cy ?? "50%");
  const isExiting = presentationDirection === "exiting";
  const radiusPct = isExiting ? 150 : presentationProgress * 150;

  return (
    <div
      style={{
        position: "absolute",
        inset: 0,
        width: "100%",
        height: "100%",
        clipPath: isExiting ? undefined : `circle(${radiusPct.toFixed(2)}% at ${cx} ${cy})`,
      }}
    >
      {children}
    </div>
  );
};

export function irisMask(props: IrisMaskProps = {}): TransitionPresentation<IrisMaskProps> {
  return { component: IrisMaskComponent, props };
}

export type SplitWipeProps = {
  [key: string]: unknown;
  direction?: "from-left" | "from-right" | "from-top" | "from-bottom" | "center-out";
  edgeColor?: string;
};

const SplitWipeComponent: React.FC<TransitionPresentationComponentProps<SplitWipeProps>> = ({
  children,
  presentationDirection,
  presentationProgress,
  passedProps,
}) => {
  const dir = passedProps.direction ?? "from-left";
  const eased = CINEMA_OUT(Math.max(0, Math.min(1, presentationProgress)));
  const isExiting = presentationDirection === "exiting";
  if (isExiting) {
    return (
      <div style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }}>
        {children}
      </div>
    );
  }
  const pct = eased * 100;
  let clipPath = `inset(0 ${(100 - pct).toFixed(2)}% 0 0)`;
  if (dir === "from-right") clipPath = `inset(0 0 0 ${(100 - pct).toFixed(2)}%)`;
  else if (dir === "from-top") clipPath = `inset(0 0 ${(100 - pct).toFixed(2)}% 0)`;
  else if (dir === "from-bottom") clipPath = `inset(${(100 - pct).toFixed(2)}% 0 0 0)`;
  else if (dir === "center-out") {
    const half = Math.max(0, 50 - pct * 0.5);
    clipPath = `inset(0 ${half.toFixed(2)}% 0 ${half.toFixed(2)}%)`;
  }
  return (
    <div style={{ position: "absolute", inset: 0, width: "100%", height: "100%", clipPath }}>
      {children}
    </div>
  );
};

export function splitWipe(props: SplitWipeProps = {}): TransitionPresentation<SplitWipeProps> {
  return { component: SplitWipeComponent, props };
}

export type FilmFlashCutProps = {
  [key: string]: unknown;
  flashColor?: string;
  peakOpacity?: number;
};

const FilmFlashCutComponent: React.FC<TransitionPresentationComponentProps<FilmFlashCutProps>> = ({
  children,
  presentationDirection,
  presentationProgress,
  passedProps,
}) => {
  const flashColor = passedProps.flashColor ?? "#FEF3C7";
  const peak = passedProps.peakOpacity ?? 0.55;
  const isExiting = presentationDirection === "exiting";
  const visible = isExiting ? presentationProgress < 0.5 : presentationProgress >= 0.5;
  const flash = Math.sin(Math.PI * Math.max(0, Math.min(1, presentationProgress))) * peak;
  return (
    <div style={{ position: "absolute", inset: 0, width: "100%", height: "100%", opacity: visible ? 1 : 0 }}>
      {children}
      {!isExiting && flash > 0.02 ? (
        <div
          style={{
            position: "absolute",
            inset: 0,
            backgroundColor: flashColor,
            opacity: flash,
            pointerEvents: "none",
          }}
        />
      ) : null}
    </div>
  );
};

export function filmFlashCut(props: FilmFlashCutProps = {}): TransitionPresentation<FilmFlashCutProps> {
  return { component: FilmFlashCutComponent, props };
}
