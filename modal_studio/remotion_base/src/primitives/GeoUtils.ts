import * as d3 from "d3";
import { feature } from "topojson-client";
import type { Topology, GeometryCollection } from "topojson-specification";
import * as THREE from "three";

export interface SeaRouteValidationResult {
  valid: boolean;
  landHitCount: number;
  hits: Array<[number, number]>;
}

/** Verify mathematically that a maritime polyline stays off land polygons using d3.geoContains. */
export function validateSeaRoute(
  coords: Array<[number, number]>,
  landGeoJson: d3.GeoPermissibleObjects,
  stepsPerSeg = 12,
): SeaRouteValidationResult {
  const hits: Array<[number, number]> = [];
  for (let i = 0; i < coords.length - 1; i += 1) {
    const a = coords[i];
    const b = coords[i + 1];
    const interp = d3.geoInterpolate(a, b);
    const steps = Math.max(2, stepsPerSeg);
    for (let s = 1; s < steps; s += 1) {
      const pt = interp(s / steps) as [number, number];
      if (d3.geoContains(landGeoJson, pt)) {
        hits.push(pt);
      }
    }
  }
  return { valid: hits.length === 0, landHitCount: hits.length, hits };
}

/** Convert geographic (lat, lon) in degrees to Three.js SphereGeometry Cartesian coordinates. */
export function latLonToVec3(lat: number, lon: number, radius: number): [number, number, number] {
  const phi = (90 - lat) * (Math.PI / 180);
  const theta = (lon + 180) * (Math.PI / 180);
  return [
    -radius * Math.sin(phi) * Math.cos(theta),
    radius * Math.cos(phi),
    radius * Math.sin(phi) * Math.sin(theta),
  ];
}

export interface EarthTextureOptions {
  width?: number;
  height?: number;
  oceanColor?: string;
  landColor?: string;
  borderColor?: string;
  graticuleColor?: string;
  borderWidth?: number;
  objectKey?: string;
}

/** Render a world-atlas TopoJSON object into a UV-aligned equirectangular THREE.CanvasTexture. */
export function makeEarthCanvasTexture(
  topoData: unknown,
  opts: EarthTextureOptions = {},
): THREE.CanvasTexture {
  const width = opts.width ?? 2048;
  const height = opts.height ?? 1024;
  const oceanColor = opts.oceanColor ?? "#0b2538";
  const landColor = opts.landColor ?? "#d7ccb6";
  const borderColor = opts.borderColor ?? "rgba(15, 23, 42, 0.35)";
  const graticuleColor = opts.graticuleColor ?? "rgba(255, 255, 255, 0.08)";
  const borderWidth = opts.borderWidth ?? 1;
  const objectKey = opts.objectKey ?? "countries";

  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    throw new Error("makeEarthCanvasTexture could not acquire 2D canvas context.");
  }

  ctx.fillStyle = oceanColor;
  ctx.fillRect(0, 0, width, height);

  const projection = d3
    .geoEquirectangular()
    .scale(width / (2 * Math.PI))
    .translate([width / 2, height / 2]);
  const pathGen = d3.geoPath(projection, ctx);

  ctx.beginPath();
  pathGen(d3.geoGraticule10());
  ctx.strokeStyle = graticuleColor;
  ctx.lineWidth = Math.max(0.75, borderWidth * 0.8);
  ctx.stroke();

  const topo = topoData as Topology<{ [key: string]: GeometryCollection }>;
  const targetObj = topo.objects[objectKey] ?? topo.objects.land ?? Object.values(topo.objects)[0];
  const geo = feature(topo, targetObj);

  ctx.beginPath();
  pathGen(geo);
  ctx.fillStyle = landColor;
  ctx.fill();
  ctx.strokeStyle = borderColor;
  ctx.lineWidth = borderWidth;
  ctx.stroke();

  const texture = new THREE.CanvasTexture(canvas);
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.ClampToEdgeWrapping;
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.needsUpdate = true;
  return texture;
}

export interface MapLabelInput {
  id: string;
  lon: number;
  lat: number;
  widthPx?: number;
  heightPx?: number;
}

export interface ProjectedMapLabel<T extends MapLabelInput = MapLabelInput> {
  item: T;
  anchorX: number;
  anchorY: number;
  x: number;
  y: number;
  visible: boolean;
}

/** Deterministically project geographic labels and offset overlapping boxes vertically within bounds. */
export function projectSmartLabels<T extends MapLabelInput>(
  items: T[],
  projection: d3.GeoProjection,
  bounds: { width: number; height: number; pad?: number },
  minGapPx = 10,
): Array<ProjectedMapLabel<T>> {
  const pad = bounds.pad ?? 12;
  const placed: Array<{ x: number; y: number; w: number; h: number }> = [];
  const results: Array<ProjectedMapLabel<T>> = [];

  for (const item of items) {
    const pt = projection([item.lon, item.lat]);
    if (!pt) {
      results.push({ item, anchorX: -999, anchorY: -999, x: -999, y: -999, visible: false });
      continue;
    }
    const w = item.widthPx ?? 140;
    const h = item.heightPx ?? 34;
    let x = Math.min(bounds.width - pad - w / 2, Math.max(pad + w / 2, pt[0]));
    let y = Math.min(bounds.height - pad - h / 2, Math.max(pad + h / 2, pt[1]));

    for (let attempt = 0; attempt < 16; attempt += 1) {
      const collides = placed.some(
        (b) =>
          Math.abs(x - b.x) < (w + b.w) * 0.5 + minGapPx &&
          Math.abs(y - b.y) < (h + b.h) * 0.5 + minGapPx,
      );
      if (!collides) break;
      const step = Math.ceil((attempt + 1) / 2) * (h + minGapPx);
      y = attempt % 2 === 0 ? pt[1] - step : pt[1] + step;
      y = Math.min(bounds.height - pad - h / 2, Math.max(pad + h / 2, y));
      x = Math.min(bounds.width - pad - w / 2, Math.max(pad + w / 2, x));
    }

    placed.push({ x, y, w, h });
    results.push({ item, anchorX: pt[0], anchorY: pt[1], x, y, visible: true });
  }
  return results;
}

/** Compute an exact geodesic (great-circle) coordinate polyline between two [lon, lat] points. */
export function greatCircleArc(
  from: [number, number],
  to: [number, number],
  steps = 48,
): Array<[number, number]> {
  const n = Math.max(2, Math.round(steps));
  const interp = d3.geoInterpolate(from, to);
  const out: Array<[number, number]> = [];
  for (let i = 0; i <= n; i += 1) {
    out.push(interp(i / n) as [number, number]);
  }
  return out;
}

/**
 * GEOlayers-style Trim-Path helper for geographic routes & country borders:
 * slices a [lon, lat] polyline smoothly by progress [0..1] and returns both raw coords,
 * moving head point, and a ready-to-render GeoJSON LineString Feature.
 */
export function trimGeoLine(
  coords: ReadonlyArray<[number, number]>,
  progress: number,
): {
  coords: Array<[number, number]>;
  head: [number, number];
  geojson: GeoJSON.Feature<GeoJSON.LineString>;
} {
  if (coords.length === 0) {
    const zero: [number, number] = [0, 0];
    return {
      coords: [zero, zero],
      head: zero,
      geojson: { type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [zero, zero] } },
    };
  }
  if (coords.length === 1) {
    const pt = coords[0];
    return {
      coords: [pt, pt],
      head: pt,
      geojson: { type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [pt, pt] } },
    };
  }
  const p = Math.max(0, Math.min(1, progress));
  const segLens: number[] = [];
  let total = 0;
  for (let i = 0; i < coords.length - 1; i += 1) {
    const dx = coords[i + 1][0] - coords[i][0];
    const dy = coords[i + 1][1] - coords[i][1];
    const l = Math.hypot(dx, dy);
    segLens.push(l);
    total += l;
  }
  const target = total * p;
  const out: Array<[number, number]> = [coords[0]];
  let acc = 0;
  for (let i = 0; i < segLens.length; i += 1) {
    const l = segLens[i];
    if (acc + l >= target) {
      const rem = l > 1e-9 ? (target - acc) / l : 0;
      const a = coords[i];
      const b = coords[i + 1];
      out.push([a[0] + (b[0] - a[0]) * rem, a[1] + (b[1] - a[1]) * rem]);
      break;
    }
    acc += l;
    out.push(coords[i + 1]);
  }
  if (out.length < 2) {
    out.push(coords[0]);
  }
  const head = out[out.length - 1];
  return {
    coords: out,
    head,
    geojson: {
      type: "Feature",
      properties: {},
      geometry: { type: "LineString", coordinates: out },
    },
  };
}

/**
 * Spotlight Region Isolation mask: builds a GeoJSON Polygon covering the globe
 * with clean interior cutout hole(s) over target region ring(s), dimming the rest of the world.
 */
export function createWorldDimMask(
  focusRings: ReadonlyArray<ReadonlyArray<[number, number]>>,
): GeoJSON.Feature<GeoJSON.Polygon> {
  const outerRing: Array<[number, number]> = [
    [-180, -85],
    [180, -85],
    [180, 85],
    [-180, 85],
    [-180, -85],
  ];
  const holes: Array<Array<[number, number]>> = [];
  for (const ring of focusRings) {
    if (ring.length < 3) continue;
    const copy = ring.map((pt) => [pt[0], pt[1]] as [number, number]);
    const first = copy[0];
    const last = copy[copy.length - 1];
    if (first[0] !== last[0] || first[1] !== last[1]) {
      copy.push([first[0], first[1]]);
    }
    holes.push(copy);
  }
  return {
    type: "Feature",
    properties: {},
    geometry: {
      type: "Polygon",
      coordinates: [outerRing, ...holes],
    },
  };
}

/**
 * Extract exact Natural Earth country polygon(s) from world-atlas TopoJSON (110m/50m/10m)
 * by ISO numeric code(s) (e.g. "704" for Vietnam, "156" for China, "356" for India) —
 * guarantees 100% accurate borders without hand-guessed polygon arrays.
 */
export function extractCountryGeoJson(
  topoData: unknown,
  idOrIds: string | number | ReadonlyArray<string | number>,
  objectKey = "countries",
): GeoJSON.FeatureCollection {
  const wanted = new Set(
    (Array.isArray(idOrIds) ? idOrIds : [idOrIds]).map((x) => String(x).padStart(3, "0")),
  );
  const topo = topoData as Topology<{ [key: string]: GeometryCollection }>;
  const targetObj = topo.objects[objectKey] ?? Object.values(topo.objects)[0];
  const fc = feature(topo, targetObj) as unknown as GeoJSON.FeatureCollection;
  const matched = (fc.features ?? []).filter((f) => {
    const rawId = f.id != null ? String(f.id) : "";
    return wanted.has(rawId.padStart(3, "0")) || wanted.has(rawId);
  });
  return {
    type: "FeatureCollection",
    features: matched,
  };
}
