import React, { useEffect, useMemo, useRef, useState } from "react";
import { AbsoluteFill, Img, cancelRender, continueRender, delayRender, useVideoConfig } from "remotion";
import { ThreeCanvas } from "@remotion/three";
import * as THREE from "three";

export interface ParallaxPhoto25DProps {
  src: string;
  depthSrc?: string;
  width?: number;
  height?: number;
  /** Horizontal parallax shift (-1..1). Drive deterministically from useCurrentFrame(). */
  offsetX?: number;
  /** Vertical parallax shift (-1..1). Drive deterministically from useCurrentFrame(). */
  offsetY?: number;
  zoom?: number;
  strength?: number;
  focusDepth?: number;
  vignette?: number;
  style?: React.CSSProperties;
}

const DepthPlaneInner: React.FC<{
  src: string;
  depthSrc: string;
  aspect: number;
  offsetX: number;
  offsetY: number;
  zoom: number;
  strength: number;
  focusDepth: number;
  vignette: number;
}> = ({ src, depthSrc, aspect, offsetX, offsetY, zoom, strength, focusDepth, vignette }) => {
  const [textures, setTextures] = useState<[THREE.Texture, THREE.Texture] | null>(null);
  const [handle] = useState<number | null>(() =>
    src && depthSrc ? delayRender(`parallax25d:${src}`) : null,
  );
  const releasedRef = useRef(false);

  useEffect(() => {
    if (!src || !depthSrc) return;
    let cancelled = false;
    const loader = new THREE.TextureLoader();
    Promise.all([loader.loadAsync(src), loader.loadAsync(depthSrc)])
      .then(([colorTex, depthTex]) => {
        colorTex.wrapS = THREE.ClampToEdgeWrapping;
        colorTex.wrapT = THREE.ClampToEdgeWrapping;
        colorTex.colorSpace = THREE.SRGBColorSpace;
        depthTex.wrapS = THREE.ClampToEdgeWrapping;
        depthTex.wrapT = THREE.ClampToEdgeWrapping;
        depthTex.colorSpace = THREE.NoColorSpace;
        if (!cancelled) {
          setTextures([colorTex, depthTex]);
        }
      })
      .catch((err) => {
        if (!cancelled && handle !== null && !releasedRef.current) {
          releasedRef.current = true;
          cancelRender(err instanceof Error ? err : new Error(String(err)));
        }
      });
    return () => {
      cancelled = true;
      if (handle !== null && !releasedRef.current) {
        releasedRef.current = true;
        continueRender(handle);
      }
    };
  }, [src, depthSrc, handle]);

  const mat = useMemo(() => {
    if (!textures) return null;
    const [colorTex, depthTex] = textures;
    return new THREE.ShaderMaterial({
      uniforms: {
        uTexture: { value: colorTex },
        uDepthMap: { value: depthTex },
        uOffset: { value: new THREE.Vector2(offsetX, offsetY) },
        uZoom: { value: zoom },
        uStrength: { value: strength },
        uFocusDepth: { value: focusDepth },
        uVignette: { value: vignette },
      },
      vertexShader: /* glsl */ `
        varying vec2 vUv;
        void main() {
          vUv = uv;
          gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        }
      `,
      fragmentShader: /* glsl */ `
        precision highp float;
        uniform sampler2D uTexture;
        uniform sampler2D uDepthMap;
        uniform vec2 uOffset;
        uniform float uZoom;
        uniform float uStrength;
        uniform float uFocusDepth;
        uniform float uVignette;
        varying vec2 vUv;
        void main() {
          vec2 centered = (vUv - 0.5) / max(uZoom, 1.0) + 0.5;
          float depth = texture2D(uDepthMap, clamp(centered, 0.002, 0.998)).r;
          vec2 shift = uOffset * (depth - uFocusDepth) * uStrength;
          vec2 displaced = clamp(centered + shift, 0.002, 0.998);
          vec4 col = texture2D(uTexture, displaced);
          float dist = length(vUv - 0.5) * 1.414;
          float vig = mix(1.0, 1.0 - smoothstep(0.45, 1.05, dist), clamp(uVignette, 0.0, 1.0));
          gl_FragColor = vec4(col.rgb * vig, col.a);
        }
      `,
      toneMapped: false,
    });
  }, [textures]);

  useEffect(() => {
    if (!mat || handle === null || releasedRef.current) return;
    let raf2 = 0;
    const raf1 = requestAnimationFrame(() => {
      raf2 = requestAnimationFrame(() => {
        if (!releasedRef.current) {
          releasedRef.current = true;
          continueRender(handle);
        }
      });
    });
    return () => {
      cancelAnimationFrame(raf1);
      if (raf2) cancelAnimationFrame(raf2);
    };
  }, [mat, handle]);

  if (!mat) return null;

  // Synchronize uniforms deterministically on every frame without rebuilding shaders.
  mat.uniforms.uOffset.value.set(offsetX, offsetY);
  mat.uniforms.uZoom.value = zoom;
  mat.uniforms.uStrength.value = strength;
  mat.uniforms.uFocusDepth.value = focusDepth;
  mat.uniforms.uVignette.value = vignette;

  return (
    <mesh>
      <planeGeometry args={[aspect, 1, 1, 1]} />
      <primitive object={mat} attach="material" />
    </mesh>
  );
};

/**
 * Deterministic 2.5D depth-displacement photo renderer consuming Depth-Anything-V2 maps
 * with Remotion delayRender locking. Falls back cleanly to smooth CSS parallax when depthSrc is omitted.
 */
export const ParallaxPhoto25D: React.FC<ParallaxPhoto25DProps> = ({
  src,
  depthSrc,
  width,
  height,
  offsetX = 0,
  offsetY = 0,
  zoom = 1.06,
  strength = 0.045,
  focusDepth = 0.5,
  vignette = 0.2,
  style,
}) => {
  const cfg = useVideoConfig();
  const w = width ?? cfg.width;
  const h = height ?? cfg.height;
  const aspect = w / Math.max(1, h);

  if (!depthSrc) {
    const tx = -offsetX * strength * w * 0.65;
    const ty = offsetY * strength * h * 0.65;
    return (
      <AbsoluteFill style={{ overflow: "hidden", ...style }}>
        <Img
          src={src}
          style={{
            width: "100%",
            height: "100%",
            objectFit: "cover",
            transform: `translate3d(${tx}px, ${ty}px, 0) scale(${Math.max(1.04, zoom)})`,
          }}
        />
      </AbsoluteFill>
    );
  }

  // Perspective camera distance=1 with fov matching exact unit height=1 at z=0.
  const fovDeg = 2 * Math.atan(0.5) * (180 / Math.PI);

  return (
    <AbsoluteFill style={{ overflow: "hidden", ...style }}>
      <ThreeCanvas
        width={w}
        height={h}
        camera={{ position: [0, 0, 1], fov: fovDeg, near: 0.1, far: 10 }}
      >
        <DepthPlaneInner
          src={src}
          depthSrc={depthSrc}
          aspect={aspect}
          offsetX={offsetX}
          offsetY={offsetY}
          zoom={zoom}
          strength={strength}
          focusDepth={focusDepth}
          vignette={vignette}
        />
      </ThreeCanvas>
    </AbsoluteFill>
  );
};

export interface EditorialCutoutProps {
  bgSrc: string;
  fgSrc: string;
  shiftX?: number;
  shiftY?: number;
  zoom?: number;
  fgParallax?: number;
  bgBlurPx?: number;
  bgDim?: number;
  fgShadow?: string;
  /** Content (typography, callouts, charts) sandwiched BEHIND the BiRefNet foreground cutout. */
  children?: React.ReactNode;
}

/** Multi-plane 2.5D editorial stage sandwiching graphics behind a BiRefNet cutout subject. */
export const EditorialCutout: React.FC<EditorialCutoutProps> = ({
  bgSrc,
  fgSrc,
  shiftX = 0,
  shiftY = 0,
  zoom = 1.04,
  fgParallax = 1.65,
  bgBlurPx = 3,
  bgDim = 0.25,
  fgShadow = "0 24px 50px rgba(0, 0, 0, 0.45)",
  children,
}) => {
  const bgTx = shiftX * 16;
  const bgTy = shiftY * 12;
  const fgTx = shiftX * 16 * fgParallax;
  const fgTy = shiftY * 12 * fgParallax;

  return (
    <AbsoluteFill style={{ overflow: "hidden" }}>
      <AbsoluteFill>
        <Img
          src={bgSrc}
          style={{
            width: "100%",
            height: "100%",
            objectFit: "cover",
            filter: `blur(${bgBlurPx}px) brightness(${Math.max(0.15, 1 - bgDim)})`,
            transform: `translate3d(${bgTx}px, ${bgTy}px, 0) scale(${zoom + 0.04})`,
          }}
        />
      </AbsoluteFill>
      <AbsoluteFill style={{ pointerEvents: "none" }}>{children}</AbsoluteFill>
      <AbsoluteFill style={{ pointerEvents: "none" }}>
        <Img
          src={fgSrc}
          style={{
            width: "100%",
            height: "100%",
            objectFit: "cover",
            filter: fgShadow ? `drop-shadow(${fgShadow})` : undefined,
            transform: `translate3d(${fgTx}px, ${fgTy}px, 0) scale(${zoom})`,
          }}
        />
      </AbsoluteFill>
    </AbsoluteFill>
  );
};
