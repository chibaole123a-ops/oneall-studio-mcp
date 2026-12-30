import React, { Suspense, useMemo } from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";
import { useThree } from "@react-three/fiber";
import { Environment, Lightformer, useGLTF } from "@react-three/drei";
import { Bloom, EffectComposer, ToneMapping, Vignette } from "@react-three/postprocessing";
import { ToneMappingMode } from "postprocessing";
import * as THREE from "three";

function createSeededRng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export interface CameraStop3D {
  frame: number;
  position: [number, number, number];
  target?: [number, number, number];
  fov?: number;
  rollDeg?: number;
}

export interface CameraRig3DProps {
  stops?: CameraStop3D[];
  position?: [number, number, number];
  target?: [number, number, number];
  fov?: number;
  rollDeg?: number;
}

function smoothstep01(t: number): number {
  const c = Math.max(0, Math.min(1, t));
  return c * c * (3 - 2 * c);
}

function lerpVec3(
  a: [number, number, number],
  b: [number, number, number],
  t: number,
): [number, number, number] {
  return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
}

/**
 * Pure deterministic camera resolver matching CameraRig3D's exact smoothstep interpolation.
 * Shared by CameraRig3D, Callout3D, and Globe3DStage for 0.0px drift 3D->2D projections.
 */
export function resolveCameraFrame(
  frame: number,
  stops: CameraStop3D[] | undefined,
  defaultPos: [number, number, number] = [0, 1.2, 4.5],
  defaultTarget: [number, number, number] = [0, 0, 0],
  defaultFov = 40,
  defaultRollDeg = 0,
): {
  pos: [number, number, number];
  target: [number, number, number];
  fov: number;
  rollDeg: number;
} {
  if (!stops || stops.length === 0) {
    return { pos: defaultPos, target: defaultTarget, fov: defaultFov, rollDeg: defaultRollDeg };
  }
  const sorted = [...stops].sort((a, b) => a.frame - b.frame);
  if (frame <= sorted[0].frame || sorted.length === 1) {
    const s = sorted[0];
    return {
      pos: s.position,
      target: s.target ?? defaultTarget,
      fov: s.fov ?? defaultFov,
      rollDeg: s.rollDeg ?? defaultRollDeg,
    };
  }
  const last = sorted[sorted.length - 1];
  if (frame >= last.frame) {
    return {
      pos: last.position,
      target: last.target ?? defaultTarget,
      fov: last.fov ?? defaultFov,
      rollDeg: last.rollDeg ?? defaultRollDeg,
    };
  }
  for (let i = 0; i < sorted.length - 1; i += 1) {
    const a = sorted[i];
    const b = sorted[i + 1];
    if (frame >= a.frame && frame <= b.frame) {
      const span = Math.max(1e-4, b.frame - a.frame);
      const u = smoothstep01((frame - a.frame) / span);
      const fA = a.fov ?? defaultFov;
      const fB = b.fov ?? fA;
      const rA = a.rollDeg ?? defaultRollDeg;
      const rB = b.rollDeg ?? defaultRollDeg;
      return {
        pos: lerpVec3(a.position, b.position, u),
        target: lerpVec3(a.target ?? defaultTarget, b.target ?? defaultTarget, u),
        fov: fA + (fB - fA) * u,
        rollDeg: rA + (rB - rA) * u,
      };
    }
  }
  return { pos: defaultPos, target: defaultTarget, fov: defaultFov, rollDeg: defaultRollDeg };
}

/**
 * Deterministic per-frame 3D camera rig driven by useThree() + useCurrentFrame().
 * Fixes @remotion/three's mount-only <ThreeCanvas camera={{...}}> limitation.
 */
export const CameraRig3D: React.FC<CameraRig3DProps> = ({
  stops,
  position = [0, 1.2, 4.5],
  target = [0, 0, 0],
  fov,
  rollDeg = 0,
}) => {
  const { camera } = useThree();
  const frame = useCurrentFrame();
  const fallbackFov = fov ?? (camera instanceof THREE.PerspectiveCamera ? camera.fov : 40);
  const resolved = resolveCameraFrame(frame, stops, position, target, fallbackFov, rollDeg);

  camera.position.set(resolved.pos[0], resolved.pos[1], resolved.pos[2]);
  camera.lookAt(resolved.target[0], resolved.target[1], resolved.target[2]);
  if (Math.abs(resolved.rollDeg) > 1e-4) {
    camera.rotateZ((resolved.rollDeg * Math.PI) / 180);
  }
  if (camera instanceof THREE.PerspectiveCamera && Math.abs(camera.fov - resolved.fov) > 1e-3) {
    camera.fov = resolved.fov;
    camera.updateProjectionMatrix();
  }
  camera.updateMatrixWorld();

  return null;
};

export interface PostFX3DProps {
  bloomIntensity?: number;
  bloomThreshold?: number;
  bloomSmoothing?: number;
  vignetteDarkness?: number;
  vignetteOffset?: number;
  enableToneMapping?: boolean;
  multisampling?: number;
}

/** Deterministic @react-three/postprocessing stack (mipmapBloom + Vignette + ACES Filmic ToneMapping). */
export const PostFX3D: React.FC<PostFX3DProps> = ({
  bloomIntensity = 0.55,
  bloomThreshold = 1.0,
  bloomSmoothing = 0.25,
  vignetteDarkness = 0.38,
  vignetteOffset = 0.22,
  enableToneMapping = true,
  multisampling = 0,
}) => (
  <EffectComposer multisampling={multisampling}>
    <Bloom
      mipmapBlur
      luminanceThreshold={bloomThreshold}
      luminanceSmoothing={bloomSmoothing}
      intensity={bloomIntensity}
    />
    <Vignette eskil={false} offset={vignetteOffset} darkness={vignetteDarkness} />
    {enableToneMapping ? <ToneMapping mode={ToneMappingMode.ACES_FILMIC} /> : <></>}
  </EffectComposer>
);

export interface GroundStage3DProps {
  width?: number;
  depth?: number;
  segments?: number;
  y?: number;
  color?: string;
  roughness?: number;
  metalness?: number;
  displacementAmp?: number;
  displacementFreq?: number;
  seed?: number;
  receiveShadow?: boolean;
  opacity?: number;
}

/** Deterministic seeded displaced 3D ground plane for grounding machinery/models with real shadows. */
export const GroundStage3D: React.FC<GroundStage3DProps> = ({
  width = 18,
  depth = 18,
  segments = 48,
  y = -1.35,
  color = "#1f2937",
  roughness = 0.92,
  metalness = 0.05,
  displacementAmp = 0.16,
  displacementFreq = 0.65,
  seed = 1969,
  receiveShadow = true,
  opacity = 1,
}) => {
  const geom = useMemo(() => {
    const segs = Math.max(4, Math.min(128, Math.round(segments)));
    const g = new THREE.PlaneGeometry(width, depth, segs, segs);
    if (displacementAmp > 1e-4) {
      const rng = createSeededRng(seed);
      const ph1 = rng() * Math.PI * 2;
      const ph2 = rng() * Math.PI * 2;
      const ph3 = rng() * Math.PI * 2;
      const posAttr = g.getAttribute("position") as THREE.BufferAttribute;
      for (let i = 0; i < posAttr.count; i += 1) {
        const px = posAttr.getX(i);
        const py = posAttr.getY(i);
        const ridge =
          Math.sin(px * displacementFreq + ph1) * Math.cos(py * displacementFreq * 0.85 + ph2) * 0.55 +
          Math.sin((px + py) * displacementFreq * 1.9 + ph3) * 0.25 +
          (rng() - 0.5) * 0.2;
        const radialFade = Math.min(1, Math.hypot(px, py) / (Math.min(width, depth) * 0.22));
        posAttr.setZ(i, ridge * displacementAmp * (0.28 + 0.72 * radialFade));
      }
      posAttr.needsUpdate = true;
    }
    g.computeVertexNormals();
    return g;
  }, [width, depth, segments, displacementAmp, displacementFreq, seed]);

  return (
    <mesh position={[0, y, 0]} rotation={[-Math.PI / 2, 0, 0]} receiveShadow={receiveShadow}>
      <primitive object={geom} attach="geometry" />
      <meshStandardMaterial
        color={color}
        roughness={roughness}
        metalness={metalness}
        transparent={opacity < 0.999}
        opacity={opacity}
      />
    </mesh>
  );
};

/** Pure projection math mapping a 3D world anchor to exact 2D screen coordinates for LeaderCallout pins. */
export function project3DToScreen(
  worldPos: [number, number, number],
  camPos: [number, number, number],
  camTarget: [number, number, number],
  fovDeg: number,
  width: number,
  height: number,
): { x: number; y: number; visible: boolean } {
  const cam = new THREE.PerspectiveCamera(fovDeg, width / Math.max(1, height), 0.1, 1000);
  cam.position.set(camPos[0], camPos[1], camPos[2]);
  cam.lookAt(camTarget[0], camTarget[1], camTarget[2]);
  cam.updateMatrixWorld();
  cam.updateProjectionMatrix();
  const projected = new THREE.Vector3(worldPos[0], worldPos[1], worldPos[2]).project(cam);
  return {
    x: (projected.x * 0.5 + 0.5) * width,
    y: (-projected.y * 0.5 + 0.5) * height,
    visible: projected.z >= -1 && projected.z <= 1,
  };
}

export interface Callout3DItem {
  id: string;
  /** Exact 3D world-space anchor [x, y, z] on the mesh part being annotated. */
  worldPos: [number, number, number];
  /** Screen-space offset [dxPx, dyPx] from the projected 3D anchor to the label anchor (default [0, -140]). */
  labelOffset?: [number, number];
  /** Optional explicit screen-space label anchor [xPx, yPx] overriding labelOffset. */
  labelPos?: [number, number];
  /** Stroke color for leader line + anchor dot. */
  lineColor?: string;
  dotRadius?: number;
  dashed?: boolean;
  showLeader?: boolean;
  opacity?: number;
  render: (pt: { x: number; y: number; lx: number; ly: number; visible: boolean }) => React.ReactNode;
}

export interface Callout3DProps {
  items: ReadonlyArray<Callout3DItem>;
  cameraStops?: CameraStop3D[];
  cameraPosition?: [number, number, number];
  cameraTarget?: [number, number, number];
  fov?: number;
  /** Optional frame override (defaults to local useCurrentFrame() matching CameraRig3D). */
  frame?: number;
  /** Margin from viewport edges (px) inside which callouts clamp/fade safely (default 48). */
  safeMarginPx?: number;
  opacity?: number;
}

/**
 * Deterministic 0.0px-drift 3D->2D callout overlay.
 * Projects exact 3D world coordinates through the same camera curve as CameraRig3D so arrows
 * and labels stay locked to moving 3D mesh parts without manual pixel guessing.
 */
export const Callout3D: React.FC<Callout3DProps> = ({
  items,
  cameraStops,
  cameraPosition = [0, 1.2, 4.5],
  cameraTarget = [0, 0, 0],
  fov = 40,
  frame: frameOverride,
  safeMarginPx = 48,
  opacity = 1,
}) => {
  const localFrame = useCurrentFrame();
  const { width, height } = useVideoConfig();
  const activeFrame = frameOverride ?? localFrame;

  const cam = resolveCameraFrame(activeFrame, cameraStops, cameraPosition, cameraTarget, fov);
  const projected = useMemo(
    () =>
      items.map((item) => {
        const pt = project3DToScreen(item.worldPos, cam.pos, cam.target, cam.fov, width, height);
        const off = item.labelOffset ?? [0, -140];
        const rawLx = item.labelPos ? item.labelPos[0] : pt.x + off[0];
        const rawLy = item.labelPos ? item.labelPos[1] : pt.y + off[1];
        const lx = Math.max(safeMarginPx, Math.min(width - safeMarginPx, rawLx));
        const ly = Math.max(safeMarginPx, Math.min(height - safeMarginPx, rawLy));
        const inView =
          pt.visible &&
          pt.x >= -80 &&
          pt.x <= width + 80 &&
          pt.y >= -80 &&
          pt.y <= height + 80;
        return { item, x: pt.x, y: pt.y, lx, ly, visible: inView };
      }),
    [items, cam.pos, cam.target, cam.fov, width, height, safeMarginPx],
  );

  if (opacity <= 0.005 || projected.length === 0) return null;

  return (
    <div style={{ position: "absolute", inset: 0, pointerEvents: "none", opacity }}>
      <svg
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        style={{ position: "absolute", inset: 0, overflow: "visible" }}
      >
        {projected.map(({ item, x, y, lx, ly, visible }) => {
          if (!visible || item.showLeader === false) return null;
          const col = item.lineColor ?? "rgba(226, 232, 240, 0.85)";
          const itemOp = item.opacity ?? 1;
          if (itemOp <= 0.005) return null;
          return (
            <g key={item.id} opacity={itemOp}>
              <line
                x1={lx}
                y1={ly}
                x2={x}
                y2={y}
                stroke={col}
                strokeWidth={1.5}
                strokeDasharray={item.dashed === false ? undefined : "4 4"}
              />
              <circle cx={x} cy={y} r={item.dotRadius ?? 4.5} fill={col} />
              <circle cx={x} cy={y} r={(item.dotRadius ?? 4.5) + 4} fill="none" stroke={col} strokeOpacity={0.38} strokeWidth={1.2} />
            </g>
          );
        })}
      </svg>
      {projected.map(({ item, x, y, lx, ly, visible }) => {
        const itemOp = item.opacity ?? 1;
        if (!visible || itemOp <= 0.005) return null;
        return (
          <div
            key={item.id}
            style={{
              position: "absolute",
              left: `${lx.toFixed(2)}px`,
              top: `${ly.toFixed(2)}px`,
              transform: "translate(-50%, -100%)",
              paddingBottom: 10,
              opacity: itemOp,
              pointerEvents: "none",
            }}
          >
            {item.render({ x, y, lx, ly, visible })}
          </div>
        );
      })}
    </div>
  );
};

export interface StudioLighting3DProps {
  /** Overall environment reflection intensity (default 1.0). */
  intensity?: number;
  /** Key softbox tint (default warm white #fff7ed). */
  keyColor?: string;
  /** Rim/fill accent tint (default cool sky #38bdf8). */
  rimColor?: string;
}

/**
 * 100% Offline Procedural Studio HDRI Environment (zero external HDR downloads).
 * Gives metallic/glass Three.js PBR meshes and loaded .glb models realistic reflections.
 */
export const StudioLighting3D: React.FC<StudioLighting3DProps> = ({
  intensity = 1.0,
  keyColor = "#fff7ed",
  rimColor = "#38bdf8",
}) => (
  <Environment resolution={64} frames={1} environmentIntensity={intensity}>
    <Lightformer form="rect" intensity={2.6} color={keyColor} scale={[8, 4, 1]} position={[4, 5, 4]} target={[0, 0, 0]} />
    <Lightformer form="rect" intensity={1.8} color={rimColor} scale={[6, 3, 1]} position={[-6, 2, -4]} target={[0, 0, 0]} />
    <Lightformer form="ring" intensity={1.1} color="#e2e8f0" scale={5} position={[0, 6, 0]} rotation={[Math.PI / 2, 0, 0]} />
  </Environment>
);

export interface GLBModel3DProps {
  /** Resolved asset URL (typically staticFile("model.glb")). */
  src: string;
  /** Uniform target bounding-box extent in world units (auto-scales model cleanly). */
  targetSize?: number;
  position?: [number, number, number];
  rotation?: [number, number, number];
  scale?: number | [number, number, number];
  center?: boolean;
}

const GLBModelInner: React.FC<GLBModel3DProps> = ({
  src,
  targetSize,
  position = [0, 0, 0],
  rotation = [0, 0, 0],
  scale = 1,
  center = true,
}) => {
  const gltf = useGLTF(src);
  const prepared = useMemo(() => {
    const clone = gltf.scene.clone(true);
    const box = new THREE.Box3().setFromObject(clone);
    const size = new THREE.Vector3();
    const ctr = new THREE.Vector3();
    box.getSize(size);
    box.getCenter(ctr);
    const maxDim = Math.max(size.x, size.y, size.z, 1e-4);
    const normScale = targetSize ? targetSize / maxDim : 1;
    if (center) {
      clone.position.set(-ctr.x * normScale, -ctr.y * normScale, -ctr.z * normScale);
    }
    clone.scale.setScalar(normScale);
    clone.traverse((obj) => {
      if ((obj as THREE.Mesh).isMesh) {
        obj.castShadow = true;
        obj.receiveShadow = true;
      }
    });
    return clone;
  }, [gltf.scene, targetSize, center]);

  return (
    <group position={position} rotation={rotation} scale={scale}>
      <primitive object={prepared} />
    </group>
  );
};

/** Deterministic glTF/GLB 3D model loader with auto-centering & targetSize normalization. */
export const GLBModel3D: React.FC<GLBModel3DProps> = (props) => (
  <Suspense fallback={null}>
    <GLBModelInner {...props} />
  </Suspense>
);

export interface FilmFinishProps {
  /** Subtle deterministic animated film grain opacity (0 disables, default 0.035). */
  grainOpacity?: number;
  /** Soft edge vignette opacity (0 disables, default 0.28). */
  vignetteOpacity?: number;
  /** Optional subtle unifying color wash (e.g. "rgba(255, 240, 215, 0.04)"). */
  tintColor?: string;
  /** Optional CSS filter applied to wrapped children (e.g. "contrast(1.04) saturate(1.05)"). */
  gradeFilter?: string;
  children?: React.ReactNode;
}

/**
 * Opt-in global optical finishing wrapper (Unifying Adjustment Layer).
 * Pulls mixed footage, photography, 2D graphics, and 3D into one cohesive lens with zero style lock-in.
 */
export const FilmFinish: React.FC<FilmFinishProps> = ({
  grainOpacity = 0.035,
  vignetteOpacity = 0.28,
  tintColor,
  gradeFilter,
  children,
}) => {
  const frame = useCurrentFrame();
  // Deterministic per-frame grain seed cycling smoothly at 15fps film cadence
  const grainSeed = Math.floor(frame / 2) % 97;

  return (
    <AbsoluteFill style={{ overflow: "hidden" }}>
      <AbsoluteFill style={gradeFilter ? { filter: gradeFilter } : undefined}>{children}</AbsoluteFill>
      {tintColor ? (
        <AbsoluteFill
          style={{
            backgroundColor: tintColor,
            mixBlendMode: "soft-light",
            pointerEvents: "none",
          }}
        />
      ) : null}
      {vignetteOpacity > 0.005 ? (
        <AbsoluteFill
          style={{
            background: `radial-gradient(ellipse at 50% 50%, rgba(0,0,0,0) 54%, rgba(0,0,0,${vignetteOpacity.toFixed(3)}) 100%)`,
            pointerEvents: "none",
          }}
        />
      ) : null}
      {grainOpacity > 0.005 ? (
        <svg
          width="100%"
          height="100%"
          style={{
            position: "absolute",
            inset: 0,
            opacity: grainOpacity,
            mixBlendMode: "overlay",
            pointerEvents: "none",
          }}
        >
          <filter id={`oneall-grain-${grainSeed}`}>
            <feTurbulence type="fractalNoise" baseFrequency="0.72" numOctaves={2} seed={grainSeed} stitchTiles="stitch" />
          </filter>
          <rect width="100%" height="100%" filter={`url(#oneall-grain-${grainSeed})`} />
        </svg>
      ) : null}
    </AbsoluteFill>
  );
};
