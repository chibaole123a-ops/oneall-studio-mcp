import React from "react";
import { AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { Circle } from "@remotion/shapes";
import { noise2D } from "@remotion/noise";
import {
  SafeZone,
  SAFE_ZONE_MARGINS,
  type SafeZonePreset,
  type WordTimestamp,
  getCaptionChunk,
} from "./primitives";

export interface DesignTokens {
  primaryColor?: string;
  secondaryColor?: string;
  accentColor?: string;
  textColor?: string;
  mutedTextColor?: string;
  fontFamily?: string;
  grainOpacity?: number;
}

export interface StudioSceneProps {
  width?: number;
  height?: number;
  fps?: number;
  durationInFrames?: number;
  design_tokens?: DesignTokens;
  scene?: {
    id?: string;
    headline?: string;
    subtext?: string;
    accentBadge?: string;
    words?: WordTimestamp[];
    safeZonePreset?: SafeZonePreset;
    showSafeZoneGuide?: boolean;
  };
}

export const StudioScene: React.FC<StudioSceneProps> = ({ design_tokens = {}, scene = {} }) => {
  const frame = useCurrentFrame();
  const { width, height, fps } = useVideoConfig();

  const bgPrimary = design_tokens.primaryColor ?? "#0b1220";
  const bgSecondary = design_tokens.secondaryColor ?? "#16243d";
  const accent = design_tokens.accentColor ?? "#38bdf8";
  const textColor = design_tokens.textColor ?? "#f8fafc";
  const mutedText = design_tokens.mutedTextColor ?? "#cbd5e1";
  const fontFamily =
    design_tokens.fontFamily ?? "'Noto Sans', 'DejaVu Sans', 'Liberation Sans', sans-serif";
  const grainOpacity = design_tokens.grainOpacity ?? 0.04;

  const preset: SafeZonePreset = scene.safeZonePreset ?? (height >= width ? "universal_9x16" : "youtube_16x9");
  const sz = SAFE_ZONE_MARGINS[preset] ?? SAFE_ZONE_MARGINS.universal_9x16;
  const contentWidth = Math.max(120, Math.round(width * ((sz.width - sz.left - sz.right) / sz.width)));

  const badgeIn = spring({ frame, fps, config: { damping: 14, stiffness: 180 } });
  const headIn = spring({ frame: Math.max(0, frame - 4), fps, config: { damping: 18, stiffness: 120 } });
  const subIn = spring({ frame: Math.max(0, frame - 10), fps, config: { damping: 18, stiffness: 120 } });
  const driftX = noise2D("orb-x", frame / Math.max(1, fps * 4), 0) * Math.round(width * 0.06);
  const driftY = Math.sin((frame / Math.max(1, fps)) * ((Math.PI * 2) / 3.6)) * Math.round(height * 0.02);
  const pulse = interpolate(Math.sin(frame / 10), [-1, 1], [0.95, 1.06]);
  const camZoom = interpolate(frame, [0, Math.max(1, fps * 6)], [1.0, 1.05], { extrapolateRight: "clamp" });
  const camPanY = interpolate(frame, [0, Math.max(1, fps * 6)], [6, -8], { extrapolateRight: "clamp" });

  const headline = scene.headline ?? "OneAll Cloud Video Studio";
  const subtext = scene.subtext ?? "";
  const accentBadge = scene.accentBadge ?? "";
  const words = scene.words ?? [];
  const { chunk, activeGlobalIndex, chunkStartIndex } = getCaptionChunk(words, frame, fps, 5);

  return (
    <AbsoluteFill
      style={{
        background: `radial-gradient(circle at 25% 20%, ${bgSecondary} 0%, ${bgPrimary} 72%)`,
        fontFamily,
        overflow: "hidden",
      }}
    >
      <AbsoluteFill style={{ transform: `scale(${camZoom}) translateY(${camPanY}px)` }}>
        <AbsoluteFill style={{ pointerEvents: "none" }}>
          <div
            style={{
              position: "absolute",
              right: -Math.round(width * 0.14) + driftX,
              top: Math.round(height * 0.08) + driftY,
              opacity: 0.22,
              transform: `scale(${pulse})`,
            }}
          >
            <Circle radius={Math.round(Math.min(width, height) * 0.28)} fill={accent} />
          </div>
          <div
            style={{
              position: "absolute",
              left: -Math.round(width * 0.18) - driftX * 0.6,
              bottom: Math.round(height * 0.14) - driftY,
              opacity: 0.12,
            }}
          >
            <Circle radius={Math.round(Math.min(width, height) * 0.22)} fill={textColor} />
          </div>
        </AbsoluteFill>

        <SafeZone preset={preset} showGuide={Boolean(scene.showSafeZoneGuide)}>
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              justifyContent: "space-between",
              width: "100%",
              height: "100%",
            }}
          >
            <div>
              {accentBadge ? (
                <div
                  style={{
                    display: "inline-block",
                    padding: `${Math.round(height * 0.008)}px ${Math.round(width * 0.032)}px`,
                    borderRadius: 999,
                    backgroundColor: accent,
                    color: "#09111f",
                    fontSize: Math.max(16, Math.round(contentWidth * 0.042)),
                    fontWeight: 800,
                    letterSpacing: 1,
                    transform: `scale(${badgeIn})`,
                    transformOrigin: "left center",
                    marginBottom: Math.round(height * 0.025),
                  }}
                >
                  {accentBadge}
                </div>
              ) : null}

              <div
                style={{
                  transform: `translateY(${(1 - headIn) * 32}px)`,
                  opacity: headIn,
                }}
              >
                <div
                  style={{
                    color: textColor,
                    fontFamily,
                    fontWeight: 800,
                    fontSize: Math.max(24, Math.round(contentWidth * 0.1)),
                    lineHeight: 1.18,
                  }}
                >
                  {headline}
                </div>
              </div>

              {subtext ? (
                <div
                  style={{
                    marginTop: Math.round(height * 0.02),
                    transform: `translateY(${(1 - subIn) * 24}px)`,
                    opacity: subIn,
                    color: mutedText,
                    fontSize: Math.max(18, Math.round(contentWidth * 0.056)),
                    lineHeight: 1.38,
                    fontWeight: 500,
                  }}
                >
                  {subtext}
                </div>
              ) : null}
            </div>

            {chunk.length > 0 ? (
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  gap: Math.max(8, Math.round(contentWidth * 0.02)),
                  padding: `${Math.round(height * 0.014)}px ${Math.round(width * 0.03)}px`,
                  borderRadius: 16,
                  backgroundColor: "rgba(9, 13, 22, 0.72)",
                }}
              >
                {chunk.map((w, idx) => {
                  const isActive = chunkStartIndex + idx === activeGlobalIndex;
                  return (
                    <span
                      key={`${w.word}-${idx}`}
                      style={{
                        color: isActive ? accent : textColor,
                        fontSize: Math.max(20, Math.round(contentWidth * 0.062)),
                        fontWeight: isActive ? 800 : 600,
                        transform: isActive ? "scale(1.06)" : "scale(1)",
                      }}
                    >
                      {w.word}
                    </span>
                  );
                })}
              </div>
            ) : (
              <div
                style={{
                  height: 6,
                  width: `${Math.round(Math.min(1, frame / Math.max(1, fps * 2.5)) * 100)}%`,
                  backgroundColor: accent,
                  borderRadius: 99,
                }}
              />
            )}
          </div>
        </SafeZone>
      </AbsoluteFill>

      {/* Subtle unifying texture / anti-banding overlay */}
      <AbsoluteFill
        style={{
          pointerEvents: "none",
          backgroundImage:
            "repeating-radial-gradient(circle at 17% 32%, rgba(255,255,255,0.03) 0, rgba(0,0,0,0.03) 2px, transparent 3px)",
          opacity: grainOpacity,
        }}
      />
    </AbsoluteFill>
  );
};
