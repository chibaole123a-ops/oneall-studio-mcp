import React from "react";
import { AbsoluteFill, useVideoConfig } from "remotion";

export type SafeZonePreset =
  | "universal_9x16"
  | "tiktok_9x16"
  | "reels_9x16"
  | "shorts_9x16"
  | "clean_9x16"
  | "youtube_16x9"
  | "cinema_21x9"
  | "square_1x1"
  | "portrait_4x5";

export const SAFE_ZONE_MARGINS: Record<
  SafeZonePreset,
  { width: number; height: number; top: number; bottom: number; left: number; right: number }
> = {
  universal_9x16: { width: 1080, height: 1920, top: 130, bottom: 280, left: 56, right: 56 },
  tiktok_9x16: { width: 1080, height: 1920, top: 140, bottom: 320, left: 64, right: 64 },
  reels_9x16: { width: 1080, height: 1920, top: 130, bottom: 280, left: 56, right: 56 },
  shorts_9x16: { width: 1080, height: 1920, top: 120, bottom: 260, left: 56, right: 56 },
  clean_9x16: { width: 1080, height: 1920, top: 64, bottom: 72, left: 48, right: 48 },
  youtube_16x9: { width: 1920, height: 1080, top: 48, bottom: 48, left: 72, right: 72 },
  cinema_21x9: { width: 2560, height: 1080, top: 48, bottom: 48, left: 96, right: 96 },
  square_1x1: { width: 1080, height: 1080, top: 60, bottom: 60, left: 60, right: 60 },
  portrait_4x5: { width: 1080, height: 1350, top: 72, bottom: 96, left: 56, right: 56 },
};

export interface SafeZoneProps {
  preset?: SafeZonePreset;
  showGuide?: boolean;
  /** Add extra bottom padding to reserve clean space above burned ASS subtitles. */
  reserveCaptionBand?: boolean;
  /** Height in logical px reserved for burned subtitles when reserveCaptionBand is true. */
  captionBandPx?: number;
  children: React.ReactNode;
  style?: React.CSSProperties;
}

export const SafeZone: React.FC<SafeZoneProps> = ({
  preset = "universal_9x16",
  showGuide = false,
  reserveCaptionBand = false,
  captionBandPx = 185,
  children,
  style,
}) => {
  const { width, height } = useVideoConfig();
  const base = SAFE_ZONE_MARGINS[preset] ?? SAFE_ZONE_MARGINS.universal_9x16;
  const sx = width / base.width;
  const sy = height / base.height;

  const padTop = Math.round(base.top * sy);
  const padBottom = Math.round((base.bottom + (reserveCaptionBand ? captionBandPx : 0)) * sy);
  const padLeft = Math.round(base.left * sx);
  const padRight = Math.round(base.right * sx);

  return (
    <AbsoluteFill
      style={{
        paddingTop: padTop,
        paddingBottom: padBottom,
        paddingLeft: padLeft,
        paddingRight: padRight,
        boxSizing: "border-box",
        ...style,
      }}
    >
      <div
        style={{
          width: "100%",
          height: "100%",
          position: "relative",
          border: showGuide ? "2px dashed rgba(255,64,64,0.85)" : undefined,
          boxSizing: "border-box",
        }}
      >
        {children}
      </div>
    </AbsoluteFill>
  );
};
