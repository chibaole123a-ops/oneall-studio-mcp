import React, { useMemo } from "react";
import { useCurrentFrame } from "remotion";
import { useThree } from "@react-three/fiber";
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

  let pos: [number, number, number] = position;
  let tgt: [number, number, number] = target;
  let effFov = fov;
  let effRoll = rollDeg;

  if (stops && stops.length > 0) {
    const sorted = [...stops].sort((a, b) => a.frame - b.frame);
    if (frame <= sorted[0].frame || sorted.length === 1) {
      const s = sorted[0];
      pos = s.position;
      tgt = s.target ?? target;
      effFov = s.fov ?? fov;
      effRoll = s.rollDeg ?? rollDeg;
    } else if (frame >= sorted[sorted.length - 1].frame) {
      const s = sorted[sorted.length - 1];
      pos = s.position;
      tgt = s.target ?? target;
      effFov = s.fov ?? fov;
      effRoll = s.rollDeg ?? rollDeg;
    } else {
      for (let i = 0; i < sorted.length - 1; i += 1) {
        const a = sorted[i];
        const b = sorted[i + 1];
        if (frame >= a.frame && frame <= b.frame) {
          const span = Math.max(1e-4, b.frame - a.frame);
          const u = smoothstep01((frame - a.frame) / span);
          pos = lerpVec3(a.position, b.position, u);
          tgt = lerpVec3(a.target ?? target, b.target ?? target, u);
          if (a.fov !== undefined || b.fov !== undefined) {
            const fA = a.fov ?? (camera instanceof THREE.PerspectiveCamera ? camera.fov : 40);
            const fB = b.fov ?? fA;
            effFov = fA + (fB - fA) * u;
          }
          const rA = a.rollDeg ?? rollDeg;
          const rB = b.rollDeg ?? rollDeg;
          effRoll = rA + (rB - rA) * u;
          break;
        }
      }
    }
  }

  camera.position.set(pos[0], pos[1], pos[2]);
  camera.lookAt(tgt[0], tgt[1], tgt[2]);
  if (Math.abs(effRoll) > 1e-4) {
    camera.rotateZ((effRoll * Math.PI) / 180);
  }
  if (effFov !== undefined && camera instanceof THREE.PerspectiveCamera && Math.abs(camera.fov - effFov) > 1e-3) {
    camera.fov = effFov;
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
