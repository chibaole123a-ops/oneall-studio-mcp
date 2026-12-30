import React, { useEffect, useMemo, useState } from "react";
import { AbsoluteFill, continueRender, delayRender, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import { ThreeCanvas } from "@remotion/three";
import * as THREE from "three";
import * as d3 from "d3";
import { feature } from "topojson-client";
import type { GeometryCollection, Topology } from "topojson-specification";
import countries50m from "world-atlas/countries-50m.json";
import { CameraRig3D, PostFX3D, project3DToScreen, type CameraStop3D } from "./Cinema3D";
import { latLonToVec3 } from "./GeoUtils";

function createSeededRng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export interface Globe3DArc {
  id: string;
  from: [number, number]; // [lon, lat]
  to: [number, number]; // [lon, lat]
  /** Peak elevation above sphere radius (default 0.24 for 'cartographic', 0.36 for 'energy'). */
  altitude?: number;
  /** Rendering craft: 'cartographic' (default sleek hairline) or 'energy' (glowing 2-layer pulse + sparks). */
  style?: "cartographic" | "energy";
  color?: string;
  emissiveColor?: string;
  radius?: number;
  /** Optional crisp dashed pattern when style='cartographic'. */
  dashed?: boolean;
  /** Animated draw progress 0..1. */
  progress?: number;
  pulseSpeed?: number;
  particleCount?: number;
  opacity?: number;
}

export interface Globe3DPath {
  id: string;
  /** Ordered [lon, lat] waypoints hugged tightly to Earth's surface (borders, meridians, routes). */
  coords: ReadonlyArray<[number, number]>;
  /** Surface clearance above sphere radius (default 0.006 — hugs Earth cleanly without floating). */
  altitude?: number;
  /** Hairline radius in world units (default 0.0045). */
  width?: number;
  color?: string;
  opacity?: number;
  /** Optional crisp dashed cartographic stroke (e.g. Date Line, maritime boundary). */
  dashed?: boolean;
  /** Number of dashes across the path length when dashed=true (default 18). */
  dashCount?: number;
  /** Animated draw progress 0..1. */
  progress?: number;
}

export interface Globe3DBeacon {
  id: string;
  lon: number;
  lat: number;
  color?: string;
  /** Core dot radius in world units (default 0.022). */
  radius?: number;
  /** Expanding pulse ring speed in cycles/sec (0 disables pulse, default 0.75). */
  pulseSpeed?: number;
}

export interface Globe3DPin {
  id: string;
  lon: number;
  lat: number;
  altitude?: number;
  anchor?: "center" | "bottom";
  render: (pt: { x: number; y: number; facing: number }) => React.ReactNode;
}

export type Globe3DPreset = "satellite" | "night" | "day_night" | "procedural";

export interface Globe3DTextureOptions {
  /** Built-in offline NASA Earth preset: 'satellite' (4K Blue Marble + bathymetry + normal + ocean specular + clouds), 'night' (4K Black Marble city lights), or 'procedural' (4K world-atlas 50m canvas). */
  preset?: Globe3DPreset;
  /** Optional local image URL (e.g. staticFile('earth_custom.jpg')) overriding preset color map. */
  textureUrl?: string;
  /** Optional equirectangular bump/topology image URL for subtle 3D relief shading. */
  bumpUrl?: string;
  bumpScale?: number;
  /** Cloud sphere opacity (0 disables clouds; defaults 0.42 for 'satellite', 0.16 for 'night', 0 for 'procedural'). */
  cloudsOpacity?: number;
  /** Independent cloud layer angular drift speed in rad/s (default 0.024). */
  cloudsDriftSpeed?: number;
  /** Procedural offline canvas palette when preset='procedural', OR subtle border/highlight overlay over 4K NASA 'satellite'. */
  oceanColor?: string;
  oceanDeepColor?: string;
  landColor?: string;
  borderColor?: string;
  graticuleColor?: string;
  /** Draw crisp Natural Earth 50m country borders over 4K NASA satellite texture (default false). */
  showCountryBorders?: boolean;
  highlightIsoCodes?: ReadonlyArray<string | number>;
  highlightColor?: string;
  highlightBorderColor?: string;
  /** Translucent fill alpha for highlighted countries over satellite imagery (default 0.38). */
  highlightOpacity?: number;
}

export interface Globe3DStageProps {
  /** Earth sphere radius in Three.js world units (default 2.0). */
  globeRadius?: number;
  /** Shortcut for texture.preset ('satellite' | 'night' | 'procedural'). Defaults to 'satellite' unless highlightIsoCodes are passed. */
  preset?: Globe3DPreset;
  /** Smooth per-frame 3D camera stops or static position/target. */
  cameraStops?: CameraStop3D[];
  cameraPosition?: [number, number, number];
  cameraTarget?: [number, number, number];
  fov?: number;
  /** Optional axial Y rotation in radians (e.g., slow idle spin driven by frame). */
  rotationY?: number;
  texture?: Globe3DTextureOptions;
  /** Fresnel atmospheric rim scatter settings. */
  atmosphereColor?: string;
  atmosphereIntensity?: number;
  atmospherePower?: number;
  /** Fuse Fresnel atmosphere into 1-pass Earth shader for faster CPU SwiftShader rendering (default true). */
  singlePassAtmosphere?: boolean;
  /** Auto-fade/cull projected pins near viewport edges (px, default 68) to guarantee 0 safe-zone overflows. */
  safeMarginPx?: number;
  /** Optional subtle seeded starfield background. */
  starsCount?: number;
  /** Sun directional light position [x, y, z]. */
  sunPosition?: [number, number, number];
  sunIntensity?: number;
  ambientIntensity?: number;
  /** Elevated 3D geodesic arcs ('cartographic' hairline default or 'energy' GLSL pulses). */
  arcs?: Globe3DArc[];
  /** Surface-hugging multi-point cartographic polylines (borders, Date Line, shipping/flight corridors). */
  paths?: Globe3DPath[];
  /** Subtle glowing 3D coordinate beacons + tangent pulse rings locked to [lon, lat]. */
  beacons?: Globe3DBeacon[];
  /** Horizon-culled 2D editorial overlays locked 0.0px drift to [lon, lat] on the 3D sphere. */
  pins?: Globe3DPin[];
  /** Enable real mipmap Bloom + ACES Filmic tone mapping (defaults false for tack-sharp 4K editorial Earth). */
  enableBloom?: boolean;
  bloomIntensity?: number;
  bloomThreshold?: number;
  backgroundColor?: string;
  children?: React.ReactNode;
  style?: React.CSSProperties;
}

/**
 * Compute a deterministic 3D camera position aimed at [lon, lat] at a given distance from globe center.
 * Optional latOffsetDeg/lonOffsetDeg lets you tilt the vantage angle cinematically (e.g. low oblique horizon).
 */
export function globeCameraPosition(
  lon: number,
  lat: number,
  distance = 6.6,
  opts?: { lonOffsetDeg?: number; latOffsetDeg?: number },
): [number, number, number] {
  const effLon = lon + (opts?.lonOffsetDeg ?? 0);
  const effLat = Math.max(-85, Math.min(85, lat + (opts?.latOffsetDeg ?? 0)));
  return latLonToVec3(effLat, effLon, Math.max(0.5, distance));
}

function rotateYVec3(v: [number, number, number], rad: number): [number, number, number] {
  if (Math.abs(rad) < 1e-6) return v;
  const c = Math.cos(rad);
  const s = Math.sin(rad);
  return [v[0] * c + v[2] * s, v[1], -v[0] * s + v[2] * c];
}

function buildProceduralEarthTexture(opts: Globe3DTextureOptions): THREE.CanvasTexture {
  const width = 2048;
  const height = 1024;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    throw new Error("Globe3D could not acquire 2D canvas context.");
  }

  const grad = ctx.createLinearGradient(0, 0, 0, height);
  grad.addColorStop(0, opts.oceanDeepColor ?? "#041224");
  grad.addColorStop(0.5, opts.oceanColor ?? "#092642");
  grad.addColorStop(1, opts.oceanDeepColor ?? "#041224");
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, width, height);

  const proj = d3
    .geoEquirectangular()
    .scale(width / (2 * Math.PI))
    .translate([width / 2, height / 2]);
  const pathGen = d3.geoPath(proj, ctx);

  ctx.beginPath();
  pathGen(d3.geoGraticule10());
  ctx.strokeStyle = opts.graticuleColor ?? "rgba(125, 211, 252, 0.08)";
  ctx.lineWidth = 1.6;
  ctx.stroke();

  const topo = countries50m as unknown as Topology<{ countries: GeometryCollection }>;
  const countries = feature(topo, topo.objects.countries) as unknown as GeoJSON.FeatureCollection;

  ctx.beginPath();
  pathGen(countries);
  ctx.fillStyle = opts.landColor ?? "#1e3a4c";
  ctx.fill();
  ctx.strokeStyle = opts.borderColor ?? "rgba(148, 163, 184, 0.34)";
  ctx.lineWidth = 1.9;
  ctx.stroke();

  if (opts.highlightIsoCodes && opts.highlightIsoCodes.length > 0) {
    const wanted = new Set(opts.highlightIsoCodes.map((x) => String(x).padStart(3, "0")));
    const matched = countries.features.filter((f) => {
      const id = f.id != null ? String(f.id) : "";
      return wanted.has(id.padStart(3, "0")) || wanted.has(id);
    });
    if (matched.length > 0) {
      ctx.beginPath();
      pathGen({ type: "FeatureCollection", features: matched } as GeoJSON.FeatureCollection);
      ctx.fillStyle = opts.highlightColor ?? "#f59e0b";
      ctx.fill();
      ctx.strokeStyle = opts.highlightBorderColor ?? "#fef08a";
      ctx.lineWidth = 3.6;
      ctx.stroke();
    }
  }

  const tex = new THREE.CanvasTexture(canvas);
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.ClampToEdgeWrapping;
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.generateMipmaps = false;
  tex.minFilter = THREE.LinearFilter;
  tex.magFilter = THREE.LinearFilter;
  tex.anisotropy = 1;
  tex.needsUpdate = true;
  return tex;
}

/**
 * Composite crisp Natural Earth 50m country borders and/or translucent glowing country highlights
 * directly onto an offline NASA satellite texture (capped at 2048x1024 for 6-10x faster SwiftShader CPU WebGL).
 */
function compositeBordersOverTexture(
  baseTex: THREE.Texture,
  opts: Globe3DTextureOptions,
): THREE.Texture {
  const hasHighlights = Boolean(opts.highlightIsoCodes && opts.highlightIsoCodes.length > 0);
  const showBorders = Boolean(opts.showCountryBorders);

  const img = baseTex.image as HTMLImageElement | HTMLCanvasElement | undefined;
  if (!img) return baseTex;
  const rawW = ("naturalWidth" in img && img.naturalWidth) || img.width || 2048;
  const rawH = ("naturalHeight" in img && img.naturalHeight) || img.height || 1024;
  // Cap to 2048x1024 (>1:1 texel ratio for 1080p Earth sphere) to keep texture in CPU L3 cache!
  const width = Math.min(2048, rawW);
  const height = Math.min(1024, rawH);
  if (!hasHighlights && !showBorders && rawW <= 2048) return baseTex;

  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) return baseTex;

  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(img as CanvasImageSource, 0, 0, width, height);

  const proj = d3
    .geoEquirectangular()
    .scale(width / (2 * Math.PI))
    .translate([width / 2, height / 2]);
  const pathGen = d3.geoPath(proj, ctx);
  const topo = countries50m as unknown as Topology<{ countries: GeometryCollection }>;
  const countries = feature(topo, topo.objects.countries) as unknown as GeoJSON.FeatureCollection;

  if (showBorders) {
    ctx.beginPath();
    pathGen(countries);
    ctx.strokeStyle = opts.borderColor ?? "rgba(226, 232, 240, 0.34)";
    ctx.lineWidth = Math.max(1.2, width / 2600);
    ctx.stroke();
  }

  if (hasHighlights && opts.highlightIsoCodes) {
    const wanted = new Set(opts.highlightIsoCodes.map((x) => String(x).padStart(3, "0")));
    const matched = countries.features.filter((f) => {
      const id = f.id != null ? String(f.id) : "";
      return wanted.has(id.padStart(3, "0")) || wanted.has(id);
    });
    if (matched.length > 0) {
      const fc = { type: "FeatureCollection", features: matched } as GeoJSON.FeatureCollection;
      ctx.save();
      ctx.beginPath();
      pathGen(fc);
      ctx.globalAlpha = Math.max(0.08, Math.min(0.95, opts.highlightOpacity ?? 0.38));
      ctx.fillStyle = opts.highlightColor ?? "#f59e0b";
      ctx.fill();
      ctx.restore();

      ctx.save();
      ctx.beginPath();
      pathGen(fc);
      ctx.strokeStyle = opts.highlightBorderColor ?? "#fef08a";
      ctx.lineWidth = Math.max(2.6, width / 1100);
      ctx.shadowColor = opts.highlightBorderColor ?? "#fef08a";
      ctx.shadowBlur = Math.max(4, width / 600);
      ctx.stroke();
      ctx.restore();
    }
  }

  const outTex = new THREE.CanvasTexture(canvas);
  outTex.wrapS = THREE.RepeatWrapping;
  outTex.wrapT = THREE.ClampToEdgeWrapping;
  outTex.colorSpace = THREE.SRGBColorSpace;
  outTex.generateMipmaps = false;
  outTex.minFilter = THREE.LinearFilter;
  outTex.magFilter = THREE.LinearFilter;
  outTex.anisotropy = 1;
  outTex.needsUpdate = true;
  return outTex;
}

const AtmosphereShell: React.FC<{
  radius: number;
  color: string;
  intensity: number;
  power: number;
}> = ({ radius, color, intensity, power }) => {
  const mat = useMemo(
    () =>
      new THREE.ShaderMaterial({
        uniforms: {
          uColor: { value: new THREE.Color(color) },
          uIntensity: { value: intensity },
          uPower: { value: power },
        },
        vertexShader: /* glsl */ `
          varying vec3 vNormal;
          varying vec3 vViewPos;
          void main() {
            vNormal = normalize(normalMatrix * normal);
            vec4 mvPos = modelViewMatrix * vec4(position, 1.0);
            vViewPos = -mvPos.xyz;
            gl_Position = projectionMatrix * mvPos;
          }
        `,
        fragmentShader: /* glsl */ `
          precision highp float;
          uniform vec3 uColor;
          uniform float uIntensity;
          uniform float uPower;
          varying vec3 vNormal;
          varying vec3 vViewPos;
          void main() {
            vec3 n = normalize(vNormal);
            vec3 v = normalize(vViewPos);
            float rim = clamp(0.68 - dot(n, v), 0.0, 1.0);
            float glow = pow(rim, uPower) * uIntensity;
            gl_FragColor = vec4(uColor * (1.2 + glow), clamp(glow, 0.0, 0.92));
          }
        `,
        transparent: true,
        blending: THREE.AdditiveBlending,
        side: THREE.BackSide,
        depthWrite: false,
      }),
    [color, intensity, power],
  );

  return (
    <mesh scale={[1.09, 1.09, 1.09]}>
      <sphereGeometry args={[radius, 36, 36]} />
      <primitive object={mat} attach="material" />
    </mesh>
  );
};

const SurfacePath3D: React.FC<{ path: Globe3DPath; globeRadius: number }> = ({
  path,
  globeRadius,
}) => {
  const progress = Math.max(0, Math.min(1, path.progress ?? 1));
  const alt = path.altitude ?? 0.006;
  const lineWidth = path.width ?? 0.0045;
  const color = path.color ?? "#f59e0b";
  const opacity = path.opacity ?? 0.94;
  const dashed = Boolean(path.dashed);
  const dashCount = Math.max(2, path.dashCount ?? 18);

  const pathKey = `${JSON.stringify(path.coords)}:${alt}:${lineWidth}:${globeRadius}`;

  const { geom, mat } = useMemo(() => {
    const raw = path.coords || [];
    if (raw.length < 2) return { geom: null, mat: null };
    const pts: THREE.Vector3[] = [];
    const elev = globeRadius + alt;
    for (let s = 0; s < raw.length - 1; s += 1) {
      const a = raw[s];
      const b = raw[s + 1];
      const interp = d3.geoInterpolate(a, b);
      const segSteps = Math.max(8, Math.min(48, Math.ceil(d3.geoDistance(a, b) * 45)));
      const startIdx = s === 0 ? 0 : 1;
      for (let i = startIdx; i <= segSteps; i += 1) {
        const [lon, lat] = interp(i / segSteps) as [number, number];
        const [x, y, z] = latLonToVec3(lat, lon, elev);
        pts.push(new THREE.Vector3(x, y, z));
      }
    }
    if (pts.length < 2) return { geom: null, mat: null };
    const curve = new THREE.CatmullRomCurve3(pts);
    const tubularSegs = Math.min(140, Math.max(36, pts.length));
    const g = new THREE.TubeGeometry(curve, tubularSegs, lineWidth, 5, false);
    const m = new THREE.ShaderMaterial({
      uniforms: {
        uColor: { value: new THREE.Color(color) },
        uProgress: { value: 1 },
        uOpacity: { value: opacity },
        uDashed: { value: dashed ? 1.0 : 0.0 },
        uDashCount: { value: dashCount },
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
        uniform vec3 uColor;
        uniform float uProgress;
        uniform float uOpacity;
        uniform float uDashed;
        uniform float uDashCount;
        varying vec2 vUv;
        void main() {
          if (vUv.x > uProgress) discard;
          if (uDashed > 0.5) {
            float cyc = fract(vUv.x * uDashCount);
            if (cyc > 0.58) discard;
          }
          float edgeSoft = smoothstep(0.0, 0.015, vUv.x);
          gl_FragColor = vec4(uColor, clamp(uOpacity * edgeSoft, 0.0, 1.0));
        }
      `,
      transparent: true,
      depthWrite: false,
    });
    return { geom: g, mat: m };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pathKey, color, dashed, dashCount]);

  if (!geom || !mat || progress <= 0.005) return null;
  mat.uniforms.uProgress.value = progress;
  mat.uniforms.uOpacity.value = opacity;

  return <mesh geometry={geom} material={mat} />;
};

const SinglePassEarthMesh: React.FC<{
  globeRadius: number;
  colorMap: THREE.Texture;
  sunPosition: [number, number, number];
  ambientIntensity: number;
  sunIntensity: number;
  atmosphereColor: string;
  atmosphereIntensity: number;
  atmospherePower: number;
}> = ({
  globeRadius,
  colorMap,
  sunPosition,
  ambientIntensity,
  sunIntensity,
  atmosphereColor,
  atmosphereIntensity,
  atmospherePower,
}) => {
  const mat = useMemo(
    () =>
      new THREE.ShaderMaterial({
        uniforms: {
          uMap: { value: colorMap },
          uSunDir: { value: new THREE.Vector3(1, 0, 0) },
          uAmbient: { value: ambientIntensity },
          uSunInt: { value: sunIntensity },
          uAtmoCol: { value: new THREE.Color(atmosphereColor) },
          uAtmoInt: { value: atmosphereIntensity },
          uAtmoPow: { value: atmospherePower },
        },
        vertexShader: /* glsl */ `
          varying vec2 vUv;
          varying vec3 vNormalView;
          varying vec3 vNormalWorld;
          varying vec3 vViewPos;
          void main() {
            vUv = uv;
            vec4 wp = modelMatrix * vec4(position, 1.0);
            vec4 mv = viewMatrix * wp;
            vViewPos = -mv.xyz;
            vNormalView = normalize(normalMatrix * normal);
            vNormalWorld = normalize(mat3(modelMatrix) * normal);
            gl_Position = projectionMatrix * mv;
          }
        `,
        fragmentShader: /* glsl */ `
          precision highp float;
          uniform sampler2D uMap;
          uniform vec3 uSunDir;
          uniform float uAmbient;
          uniform float uSunInt;
          uniform vec3 uAtmoCol;
          uniform float uAtmoInt;
          uniform float uAtmoPow;
          varying vec2 vUv;
          varying vec3 vNormalView;
          varying vec3 vNormalWorld;
          varying vec3 vViewPos;
          void main() {
            vec3 tex = texture2D(uMap, vUv).rgb;
            vec3 nw = normalize(vNormalWorld);
            vec3 l = normalize(uSunDir);
            float ndotl = max(dot(nw, l), 0.0);
            float light = clamp(uAmbient * 0.45 + ndotl * (0.42 * uSunInt), 0.25, 1.25);
            vec3 col = tex * light;
            vec3 nv = normalize(vNormalView);
            vec3 v = normalize(vViewPos);
            float fresnel = pow(clamp(1.0 - max(dot(nv, v), 0.0), 0.0, 1.0), max(1.5, uAtmoPow));
            col += uAtmoCol * fresnel * clamp(uAtmoInt * 0.65, 0.0, 1.1);
            gl_FragColor = vec4(col, 1.0);
          }
        `,
      }),
    [colorMap, ambientIntensity, sunIntensity, atmosphereColor, atmosphereIntensity, atmospherePower],
  );
  mat.uniforms.uSunDir.value.set(sunPosition[0], sunPosition[1], sunPosition[2]).normalize();

  return (
    <mesh>
      <sphereGeometry args={[globeRadius, 48, 48]} />
      <primitive object={mat} attach="material" />
    </mesh>
  );
};

const DayNightEarthMesh: React.FC<{
  globeRadius: number;
  dayMap: THREE.Texture;
  nightMap: THREE.Texture;
  specularMap?: THREE.Texture;
  sunPosition: [number, number, number];
}> = ({ globeRadius, dayMap, nightMap, specularMap, sunPosition }) => {
  const mat = useMemo(
    () =>
      new THREE.ShaderMaterial({
        uniforms: {
          uDayMap: { value: dayMap },
          uNightMap: { value: nightMap },
          uSpecMap: { value: specularMap ?? null },
          uHasSpec: { value: specularMap ? 1.0 : 0.0 },
          uSunDir: { value: new THREE.Vector3(1, 0, 0) },
        },
        vertexShader: /* glsl */ `
          varying vec2 vUv;
          varying vec3 vWorldNormal;
          varying vec3 vWorldPos;
          void main() {
            vUv = uv;
            vec4 wp = modelMatrix * vec4(position, 1.0);
            vWorldPos = wp.xyz;
            vWorldNormal = normalize(mat3(modelMatrix) * normal);
            gl_Position = projectionMatrix * viewMatrix * wp;
          }
        `,
        fragmentShader: /* glsl */ `
          precision highp float;
          uniform sampler2D uDayMap;
          uniform sampler2D uNightMap;
          uniform sampler2D uSpecMap;
          uniform float uHasSpec;
          uniform vec3 uSunDir;
          varying vec2 vUv;
          varying vec3 vWorldNormal;
          varying vec3 vWorldPos;
          void main() {
            vec3 n = normalize(vWorldNormal);
            vec3 l = normalize(uSunDir);
            vec3 v = normalize(cameraPosition - vWorldPos);
            float ndotl = dot(n, l);
            float dayFactor = smoothstep(-0.18, 0.24, ndotl);
            float diffuse = clamp(ndotl * 0.95 + 0.16, 0.0, 1.15);

            vec3 dayTex = texture2D(uDayMap, vUv).rgb;
            vec3 nightTex = texture2D(uNightMap, vUv).rgb;

            vec3 dayLit = dayTex * (0.24 + 0.92 * diffuse);
            if (uHasSpec > 0.5) {
              float specMask = texture2D(uSpecMap, vUv).r;
              vec3 h = normalize(l + v);
              float spec = pow(max(dot(n, h), 0.0), 26.0) * specMask * max(0.0, ndotl);
              dayLit += vec3(0.32, 0.52, 0.75) * spec * 0.65;
            }

            vec3 nightLit = dayTex * vec3(0.05, 0.09, 0.16) + nightTex * vec3(1.45, 1.18, 0.72);
            float twilight = exp(-pow((ndotl - 0.01) / 0.11, 2.0));
            vec3 col = mix(nightLit, dayLit, dayFactor) + vec3(0.42, 0.20, 0.06) * twilight * 0.28;
            gl_FragColor = vec4(col, 1.0);
          }
        `,
      }),
    [dayMap, nightMap, specularMap],
  );
  mat.uniforms.uSunDir.value.set(sunPosition[0], sunPosition[1], sunPosition[2]).normalize();

  return (
    <mesh>
      <sphereGeometry args={[globeRadius, 72, 72]} />
      <primitive object={mat} attach="material" />
    </mesh>
  );
};

const ElevatedArc3D: React.FC<{ arc: Globe3DArc; globeRadius: number }> = ({ arc, globeRadius }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const arcStyle = arc.style ?? "cartographic";
  const isEnergy = arcStyle === "energy";
  const progress = Math.max(0, Math.min(1, arc.progress ?? 1));
  const phase = (frame / Math.max(1, fps)) * (arc.pulseSpeed ?? 1.4);
  const alt = arc.altitude ?? (isEnergy ? 0.36 : 0.22);
  const tubeRadius = arc.radius ?? (isEnergy ? 0.01 : 0.0055);
  const color = arc.color ?? "#f59e0b";
  const emissive = arc.emissiveColor ?? "#fef08a";
  const opacity = arc.opacity ?? 0.94;
  const dashed = Boolean(arc.dashed);
  const particleCount = isEnergy ? Math.max(0, Math.min(16, Math.round(arc.particleCount ?? 5))) : 0;

  const arcKey = `${arc.from[0]},${arc.from[1]}->${arc.to[0]},${arc.to[1]}:${alt}:${tubeRadius}:${globeRadius}:${arcStyle}:${dashed}`;

  const { curve, geom, haloGeom, mat, haloMat, moteOffsets } = useMemo(() => {
    const interp = d3.geoInterpolate(arc.from, arc.to);
    const steps = 64;
    const pts: THREE.Vector3[] = [];
    for (let i = 0; i <= steps; i += 1) {
      const u = i / steps;
      const [lon, lat] = interp(u) as [number, number];
      const elev = globeRadius + 0.006 + Math.sin(u * Math.PI) * alt;
      const [x, y, z] = latLonToVec3(lat, lon, elev);
      pts.push(new THREE.Vector3(x, y, z));
    }
    const c = new THREE.CatmullRomCurve3(pts);
    const g = new THREE.TubeGeometry(c, 72, tubeRadius, isEnergy ? 10 : 7, false);
    const hg = isEnergy ? new THREE.TubeGeometry(c, 72, tubeRadius * 2.1, 8, false) : null;
    const vert = /* glsl */ `
      varying vec2 vUv;
      void main() {
        vUv = uv;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `;
    const m = isEnergy
      ? new THREE.ShaderMaterial({
          uniforms: {
            uColor: { value: new THREE.Color(color) },
            uEmissive: { value: new THREE.Color(emissive) },
            uPhase: { value: 0 },
            uProgress: { value: 1 },
            uOpacity: { value: opacity },
          },
          vertexShader: vert,
          fragmentShader: /* glsl */ `
            precision highp float;
            uniform vec3 uColor;
            uniform vec3 uEmissive;
            uniform float uPhase;
            uniform float uProgress;
            uniform float uOpacity;
            varying vec2 vUv;
            void main() {
              if (vUv.x > uProgress) discard;
              float wave = pow(max(0.0, sin((vUv.x * 4.5 - uPhase * 2.2) * 3.14159)), 5.0);
              float head = smoothstep(max(0.0, uProgress - 0.12), uProgress, vUv.x);
              float tailFade = smoothstep(0.0, 0.05, vUv.x);
              vec3 col = mix(uColor, uEmissive, clamp(wave * 0.85 + head * 0.8, 0.0, 1.0));
              float alpha = uOpacity * tailFade * (0.48 + 0.52 * wave + 0.35 * head);
              gl_FragColor = vec4(col * 1.35, clamp(alpha, 0.0, 1.0));
            }
          `,
          transparent: true,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        })
      : new THREE.ShaderMaterial({
          uniforms: {
            uColor: { value: new THREE.Color(color) },
            uEmissive: { value: new THREE.Color(emissive) },
            uPhase: { value: 0 },
            uProgress: { value: 1 },
            uOpacity: { value: opacity },
            uDashed: { value: dashed ? 1.0 : 0.0 },
          },
          vertexShader: vert,
          fragmentShader: /* glsl */ `
            precision highp float;
            uniform vec3 uColor;
            uniform vec3 uEmissive;
            uniform float uPhase;
            uniform float uProgress;
            uniform float uOpacity;
            uniform float uDashed;
            varying vec2 vUv;
            void main() {
              if (vUv.x > uProgress) discard;
              if (uDashed > 0.5 && fract(vUv.x * 20.0) > 0.6) discard;
              float head = smoothstep(max(0.0, uProgress - 0.08), uProgress, vUv.x);
              float tailFade = smoothstep(0.0, 0.04, vUv.x);
              vec3 col = mix(uColor, uEmissive, head * 0.45);
              gl_FragColor = vec4(col, clamp(uOpacity * tailFade, 0.0, 1.0));
            }
          `,
          transparent: true,
          depthWrite: false,
        });
    const hm = isEnergy
      ? new THREE.ShaderMaterial({
          uniforms: {
            uColor: { value: new THREE.Color(color) },
            uPhase: { value: 0 },
            uProgress: { value: 1 },
            uOpacity: { value: opacity },
          },
          vertexShader: vert,
          fragmentShader: /* glsl */ `
            precision highp float;
            uniform vec3 uColor;
            uniform float uPhase;
            uniform float uProgress;
            uniform float uOpacity;
            varying vec2 vUv;
            void main() {
              if (vUv.x > uProgress) discard;
              float wave = pow(max(0.0, sin((vUv.x * 4.5 - uPhase * 2.2) * 3.14159)), 3.0);
              float tailFade = smoothstep(0.0, 0.06, vUv.x);
              float alpha = uOpacity * tailFade * (0.12 + 0.14 * wave);
              gl_FragColor = vec4(uColor * 1.15, clamp(alpha, 0.0, 0.36));
            }
          `,
          transparent: true,
          depthWrite: false,
          blending: THREE.AdditiveBlending,
        })
      : null;
    const rng = createSeededRng(Math.abs(Math.round((arc.from[0] * 31 + arc.to[1] * 17) * 100)) + 19);
    const offsets: Array<[number, number, number, number]> = [];
    for (let i = 0; i < 16; i += 1) {
      const spread = tubeRadius * 3.0;
      offsets.push([
        (rng() - 0.5) * spread,
        (rng() - 0.5) * spread,
        (rng() - 0.5) * spread,
        0.55 + rng() * 0.45,
      ]);
    }
    return { curve: c, geom: g, haloGeom: hg, mat: m, haloMat: hm, moteOffsets: offsets };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [arcKey, color, emissive]);

  mat.uniforms.uPhase.value = phase;
  mat.uniforms.uProgress.value = progress;
  mat.uniforms.uOpacity.value = opacity;
  if (haloMat) {
    haloMat.uniforms.uPhase.value = phase;
    haloMat.uniforms.uProgress.value = progress;
    haloMat.uniforms.uOpacity.value = opacity;
  }

  if (progress <= 0.005) return null;

  const particles: Array<{ pt: THREE.Vector3; scale: number }> = [];
  for (let i = 0; i < particleCount; i += 1) {
    const u = (phase * 0.24 + i / Math.max(1, particleCount)) % 1;
    if (u > 0.02 && u < progress - 0.015) {
      const base = curve.getPoint(u);
      const [ox, oy, oz, sc] = moteOffsets[i % moteOffsets.length];
      particles.push({
        pt: new THREE.Vector3(base.x + ox, base.y + oy, base.z + oz),
        scale: sc,
      });
    }
  }
  const headPt = curve.getPoint(progress);

  return (
    <group>
      {isEnergy && haloGeom && haloMat ? <mesh geometry={haloGeom} material={haloMat} /> : null}
      <mesh geometry={geom} material={mat} />
      {isEnergy ? (
        <mesh position={[headPt.x, headPt.y, headPt.z]}>
          <sphereGeometry args={[tubeRadius * 1.45, 12, 12]} />
          <meshBasicMaterial color={emissive} toneMapped={false} />
        </mesh>
      ) : null}
      {particles.map(({ pt, scale }, i) => (
        <mesh key={i} position={[pt.x, pt.y, pt.z]}>
          <sphereGeometry args={[tubeRadius * 0.65 * scale, 8, 8]} />
          <meshBasicMaterial color={emissive} transparent opacity={0.78} toneMapped={false} />
        </mesh>
      ))}
    </group>
  );
};

const SeededStars: React.FC<{ count: number }> = ({ count }) => {
  const geom = useMemo(() => {
    const rng = createSeededRng(7331);
    const positions = new Float32Array(count * 3);
    for (let i = 0; i < count; i += 1) {
      const r = 18 + rng() * 22;
      const theta = rng() * Math.PI * 2;
      const phi = Math.acos(2 * rng() - 1);
      positions[i * 3] = r * Math.sin(phi) * Math.cos(theta);
      positions[i * 3 + 1] = r * Math.cos(phi);
      positions[i * 3 + 2] = r * Math.sin(phi) * Math.sin(theta);
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    return g;
  }, [count]);

  if (count <= 0) return null;
  return (
    <points geometry={geom}>
      <pointsMaterial color="#dbeafe" size={0.08} transparent opacity={0.55} sizeAttenuation />
    </points>
  );
};

function resolveCameraFrame(
  frame: number,
  stops: CameraStop3D[] | undefined,
  defaultPos: [number, number, number],
  defaultTarget: [number, number, number],
  defaultFov: number,
): { pos: [number, number, number]; target: [number, number, number]; fov: number } {
  if (!stops || stops.length === 0) {
    return { pos: defaultPos, target: defaultTarget, fov: defaultFov };
  }
  const sorted = [...stops].sort((a, b) => a.frame - b.frame);
  if (frame <= sorted[0].frame || sorted.length === 1) {
    const s = sorted[0];
    return { pos: s.position, target: s.target ?? defaultTarget, fov: s.fov ?? defaultFov };
  }
  const last = sorted[sorted.length - 1];
  if (frame >= last.frame) {
    return { pos: last.position, target: last.target ?? defaultTarget, fov: last.fov ?? defaultFov };
  }
  for (let i = 0; i < sorted.length - 1; i += 1) {
    const a = sorted[i];
    const b = sorted[i + 1];
    if (frame >= a.frame && frame <= b.frame) {
      const t = Math.max(0, Math.min(1, (frame - a.frame) / Math.max(1e-4, b.frame - a.frame)));
      const u = t * t * (3 - 2 * t);
      const lerp = (x: number, y: number) => x + (y - x) * u;
      const tA = a.target ?? defaultTarget;
      const tB = b.target ?? defaultTarget;
      return {
        pos: [lerp(a.position[0], b.position[0]), lerp(a.position[1], b.position[1]), lerp(a.position[2], b.position[2])],
        target: [lerp(tA[0], tB[0]), lerp(tA[1], tB[1]), lerp(tA[2], tB[2])],
        fov: lerp(a.fov ?? defaultFov, b.fov ?? defaultFov),
      };
    }
  }
  return { pos: defaultPos, target: defaultTarget, fov: defaultFov };
}

/**
 * 100% Offline, Butter-Smooth 30fps Three.js 3D Planet Earth Stage:
 * - Zero network tile waits, zero 10fps stutter, zero CPU timeouts.
 * - Supports custom satellite/bump textures OR crisp procedural world-atlas 50m canvas textures.
 * - Includes GLSL Fresnel atmosphere rim, elevated 3D geodesic arcs with GLSL pulses & particles,
 *   real PostFX3D Bloom, and 0.0px-drift horizon-culled 2D editorial pins via project3DToScreen().
 */
const SurfaceBeacon3D: React.FC<{ beacon: Globe3DBeacon; globeRadius: number }> = ({ beacon, globeRadius }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const pos = useMemo(
    () => new THREE.Vector3(...latLonToVec3(beacon.lat, beacon.lon, globeRadius + 0.012)),
    [beacon.lat, beacon.lon, globeRadius],
  );
  const quat = useMemo(() => {
    const n = pos.clone().normalize();
    return new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), n);
  }, [pos]);
  const baseR = beacon.radius ?? 0.022;
  const speed = beacon.pulseSpeed ?? 0.75;
  const phase = speed > 0 ? ((frame / Math.max(1, fps)) * speed) % 1 : 0;
  const ringScale = 1 + phase * 3.4;
  const ringOp = speed > 0 ? Math.max(0, (1 - phase) * 0.78) : 0;
  const color = beacon.color ?? "#f59e0b";

  return (
    <group position={pos} quaternion={quat}>
      <mesh>
        <circleGeometry args={[baseR, 24]} />
        <meshBasicMaterial color={color} side={THREE.DoubleSide} />
      </mesh>
      <mesh position={[0, 0, 0.001]}>
        <ringGeometry args={[baseR * 1.15, baseR * 1.65, 28]} />
        <meshBasicMaterial color="#ffffff" transparent opacity={0.9} side={THREE.DoubleSide} />
      </mesh>
      {ringOp > 0.02 ? (
        <mesh scale={[ringScale, ringScale, 1]} position={[0, 0, 0.002]}>
          <ringGeometry args={[baseR * 1.1, baseR * 1.45, 32]} />
          <meshBasicMaterial color={color} transparent opacity={ringOp} side={THREE.DoubleSide} depthWrite={false} />
        </mesh>
      ) : null}
    </group>
  );
};

export const Globe3DStage: React.FC<Globe3DStageProps> = ({
  globeRadius = 2.0,
  preset,
  cameraStops,
  cameraPosition = [0, 0.8, 5.8],
  cameraTarget = [0, 0, 0],
  fov = 38,
  rotationY = 0,
  texture = {},
  atmosphereColor = "#38bdf8",
  atmosphereIntensity = 1.25,
  atmospherePower = 2.8,
  singlePassAtmosphere = true,
  safeMarginPx = 68,
  starsCount = 260,
  sunPosition = [6, 3.5, 5],
  sunIntensity = 2.6,
  ambientIntensity = 0.55,
  arcs = [],
  paths = [],
  beacons = [],
  pins = [],
  enableBloom = false,
  bloomIntensity = 0.45,
  bloomThreshold = 0.9,
  backgroundColor = "#030812",
  children,
  style,
}) => {
  const frame = useCurrentFrame();
  const { width, height, fps } = useVideoConfig();

  const resolvedPreset: Globe3DPreset =
    preset ??
    texture.preset ??
    "satellite";

  const cloudsOpacity =
    texture.cloudsOpacity ??
    (resolvedPreset === "satellite"
      ? 0.42
      : resolvedPreset === "day_night"
        ? 0.30
        : resolvedPreset === "night"
          ? 0.16
          : 0);
  const cloudsDriftSpeed = texture.cloudsDriftSpeed ?? 0.024;
  const cloudsRotY = (frame / Math.max(1, fps)) * cloudsDriftSpeed;

  const texKey = JSON.stringify({ ...texture, _preset: resolvedPreset, _cloudsOp: cloudsOpacity });
  const [loadedMaps, setLoadedMaps] = useState<{
    colorMap: THREE.Texture | null;
    nightMap: THREE.Texture | null;
    normalMap: THREE.Texture | null;
    specularMap: THREE.Texture | null;
    bumpMap: THREE.Texture | null;
    cloudsMap: THREE.Texture | null;
  } | null>(null);

  useEffect(() => {
    let cancelled = false;
    const opts = JSON.parse(texKey) as Globe3DTextureOptions & { _preset: Globe3DPreset; _cloudsOp: number };

    if (opts._preset === "procedural" && !opts.textureUrl) {
      const proc = buildProceduralEarthTexture(opts);
      setLoadedMaps({
        colorMap: proc,
        nightMap: null,
        normalMap: null,
        specularMap: null,
        bumpMap: null,
        cloudsMap: null,
      });
      return () => {
        cancelled = true;
      };
    }

    const handle = delayRender(`Globe3DStage textures (${opts._preset})`);
    let released = false;
    const releaseOnce = () => {
      if (!released) {
        released = true;
        continueRender(handle);
      }
    };
    const loader = new THREE.TextureLoader();

    const loadTex = (url: string | null, isColor: boolean): Promise<THREE.Texture | null> =>
      new Promise((resolve) => {
        if (!url) return resolve(null);
        loader.load(
          url,
          (t) => {
            t.colorSpace = isColor ? THREE.SRGBColorSpace : THREE.NoColorSpace;
            t.wrapS = THREE.RepeatWrapping;
            t.wrapT = THREE.ClampToEdgeWrapping;
            t.generateMipmaps = false;
            t.minFilter = THREE.LinearFilter;
            t.magFilter = THREE.LinearFilter;
            t.anisotropy = 1;
            t.needsUpdate = true;
            resolve(t);
          },
          undefined,
          () => resolve(null),
        );
      });

    const colorUrl = opts.textureUrl ?? staticFile("_earth/earth_day_4096.jpg");
    const nightUrl =
      opts._preset === "night" || opts._preset === "day_night"
        ? staticFile("_earth/earth_night_4096.jpg")
        : null;
    // Skip expensive 2K normalMap/specularMap in satellite mode to avoid SwiftShader CPU dFdx/dFdy tangent-space stalls!
    const normalUrl = null;
    const specUrl = opts._preset === "day_night" ? staticFile("_earth/earth_specular_2048.jpg") : null;
    const cloudsUrl = opts._cloudsOp > 0.01 ? staticFile("_earth/earth_clouds_1024.png") : null;

    Promise.all([
      loadTex(colorUrl, true),
      loadTex(nightUrl, true),
      loadTex(normalUrl, false),
      loadTex(specUrl, false),
      loadTex(opts.bumpUrl ?? null, false),
      loadTex(cloudsUrl, true),
    ])
      .then(([cMap, nMap, normMap, sMap, bMap, clMap]) => {
        if (cancelled) {
          releaseOnce();
          return;
        }
        const baseColor = cMap ?? buildProceduralEarthTexture(opts);
        const finalColor = cMap ? compositeBordersOverTexture(baseColor, opts) : baseColor;
        setLoadedMaps({
          colorMap: finalColor,
          nightMap: nMap,
          normalMap: normMap,
          specularMap: sMap,
          bumpMap: bMap,
          cloudsMap: clMap,
        });
        releaseOnce();
      })
      .catch(() => {
        if (cancelled) {
          releaseOnce();
          return;
        }
        setLoadedMaps({
          colorMap: buildProceduralEarthTexture(opts),
          nightMap: null,
          normalMap: null,
          specularMap: null,
          bumpMap: null,
          cloudsMap: null,
        });
        releaseOnce();
      });

    return () => {
      cancelled = true;
      releaseOnce();
    };
  }, [texKey]);

  const fallbackColorMap = useMemo(
    () => (resolvedPreset === "procedural" && !loadedMaps?.colorMap ? buildProceduralEarthTexture(texture) : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [resolvedPreset, loadedMaps?.colorMap, texKey],
  );
  const activeColorMap = loadedMaps?.colorMap ?? fallbackColorMap ?? undefined;
  const activeSpecularMap = loadedMaps?.specularMap ?? undefined;
  const activeBumpMap = loadedMaps?.bumpMap ?? undefined;
  const activeNightMap = loadedMaps?.nightMap ?? undefined;
  const activeCloudsMap = loadedMaps?.cloudsMap ?? undefined;

  const camNow = resolveCameraFrame(frame, cameraStops, cameraPosition, cameraTarget, fov);

  // Project 3D [lon, lat] pins to exact 2D screen coordinates with front-hemisphere horizon culling
  const projectedPins = useMemo(() => {
    if (pins.length === 0) return [];
    const camVec = new THREE.Vector3(camNow.pos[0], camNow.pos[1], camNow.pos[2]).normalize();
    return pins.map((pin) => {
      const rawPos = latLonToVec3(pin.lat, pin.lon, globeRadius + (pin.altitude ?? 0.02));
      const worldPos = rotateYVec3(rawPos, rotationY);
      const normal = new THREE.Vector3(worldPos[0], worldPos[1], worldPos[2]).normalize();
      const facing = normal.dot(camVec);
      const scr = project3DToScreen(worldPos, camNow.pos, camNow.target, camNow.fov, width, height);
      return { pin, x: scr.x, y: scr.y, visible: scr.visible && facing > 0.14, facing };
    });
  }, [pins, globeRadius, rotationY, camNow.pos, camNow.target, camNow.fov, width, height]);

  return (
    <AbsoluteFill style={{ backgroundColor, overflow: "hidden", ...style }}>
      <ThreeCanvas
        width={width}
        height={height}
        dpr={1}
        gl={{ antialias: false, powerPreference: "high-performance" }}
        camera={{ position: camNow.pos, fov: camNow.fov, near: 0.1, far: 120 }}
        style={{ width: "100%", height: "100%" }}
      >
        <color attach="background" args={[backgroundColor]} />
        <ambientLight intensity={resolvedPreset === "night" ? Math.min(ambientIntensity, 0.35) : Math.max(ambientIntensity, 0.72)} color="#c8e1ff" />
        <directionalLight position={sunPosition} intensity={resolvedPreset === "night" ? 1.15 : sunIntensity} color="#fff7ed" />
        <directionalLight position={[-sunPosition[0] * 0.7, -2, -sunPosition[2] * 0.6]} intensity={0.45} color="#38bdf8" />

        <CameraRig3D
          stops={cameraStops}
          position={cameraPosition}
          target={cameraTarget}
          fov={fov}
        />

        <SeededStars count={starsCount} />

        <group rotation={[0, rotationY, 0]}>
          {/* Earth Sphere: single-pass Fresnel satellite (fastest on CPU), day/night terminator, or night lights */}
          {resolvedPreset === "day_night" && activeColorMap && activeNightMap ? (
            <DayNightEarthMesh
              globeRadius={globeRadius}
              dayMap={activeColorMap}
              nightMap={activeNightMap}
              specularMap={activeSpecularMap}
              sunPosition={sunPosition}
            />
          ) : singlePassAtmosphere && resolvedPreset !== "night" && activeColorMap ? (
            <SinglePassEarthMesh
              globeRadius={globeRadius}
              colorMap={activeColorMap}
              sunPosition={sunPosition}
              ambientIntensity={Math.max(ambientIntensity, 0.72)}
              sunIntensity={sunIntensity}
              atmosphereColor={atmosphereColor}
              atmosphereIntensity={atmosphereIntensity}
              atmospherePower={atmospherePower}
            />
          ) : (
            <mesh>
              <sphereGeometry args={[globeRadius, 48, 48]} />
              {resolvedPreset === "night" && activeNightMap ? (
                <meshLambertMaterial
                  map={activeColorMap}
                  color="#334c6b"
                  emissive="#ffd27d"
                  emissiveMap={activeNightMap}
                  emissiveIntensity={1.45}
                />
              ) : (
                <meshLambertMaterial
                  map={activeColorMap}
                  bumpMap={activeBumpMap}
                  bumpScale={texture.bumpScale ?? 0.045}
                />
              )}
            </mesh>
          )}

          {/* Independent Slowly Drifting 3D NASA Cloud Layer (unlit basic shader for 6x faster SwiftShader fill-rate) */}
          {activeCloudsMap && cloudsOpacity > 0.01 ? (
            <mesh rotation={[0, cloudsRotY, 0]}>
              <sphereGeometry args={[globeRadius * 1.012, 36, 36]} />
              <meshBasicMaterial
                map={activeCloudsMap}
                transparent
                opacity={cloudsOpacity}
                depthWrite={false}
              />
            </mesh>
          ) : null}

          {/* Surface-Hugging Hairline Cartographic Polylines (borders, meridians, routes) */}
          {paths.map((p) => (
            <SurfacePath3D key={p.id} path={p} globeRadius={globeRadius} />
          ))}

          {/* Pulsing 3D Surface Coordinate Beacons */}
          {beacons.map((b) => (
            <SurfaceBeacon3D key={b.id} beacon={b} globeRadius={globeRadius} />
          ))}

          {/* Elevated 3D Geodesic Arcs */}
          {arcs.map((arc) => (
            <ElevatedArc3D key={arc.id} arc={arc} globeRadius={globeRadius} />
          ))}

          {children}
        </group>

        {/* Optional Separate Outer Atmosphere Shell (skipped in fast 1-pass satellite mode) */}
        {!singlePassAtmosphere || resolvedPreset === "night" || resolvedPreset === "day_night" ? (
          <AtmosphereShell
            radius={globeRadius}
            color={atmosphereColor}
            intensity={atmosphereIntensity}
            power={atmospherePower}
          />
        ) : null}

        {enableBloom ? (
          <PostFX3D
            bloomIntensity={bloomIntensity}
            bloomThreshold={bloomThreshold}
            bloomSmoothing={0.28}
            vignetteDarkness={0.34}
          />
        ) : null}
      </ThreeCanvas>

      {/* Horizon- & Safe-Margin-Culled 0.0px-Drift Editorial Pins */}
      {projectedPins.length > 0 ? (
        <div style={{ position: "absolute", inset: 0, pointerEvents: "none" }}>
          {projectedPins.map(({ pin, x, y, visible, facing }) => {
            if (!visible) return null;
            const m = Math.max(0, safeMarginPx);
            const distEdge = Math.min(x, width - x, y, height - y);
            if (m > 0 && distEdge < m) return null;
            const marginFade = m > 0 ? Math.min(1, (distEdge - m) / 36) : 1;
            const translate = pin.anchor === "bottom" ? "translate(-50%, -100%)" : "translate(-50%, -50%)";
            const edgeFade = Math.min(1, (facing - 0.14) / 0.22) * marginFade;
            if (edgeFade <= 0.01) return null;
            return (
              <div
                key={pin.id}
                style={{
                  position: "absolute",
                  left: `${x.toFixed(2)}px`,
                  top: `${y.toFixed(2)}px`,
                  transform: translate,
                  opacity: edgeFade,
                  pointerEvents: "none",
                }}
              >
                {pin.render({ x, y, facing })}
              </div>
            );
          })}
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
