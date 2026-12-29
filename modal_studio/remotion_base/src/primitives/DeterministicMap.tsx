import React, { useEffect, useRef, useState } from "react";
import { continueRender, delayRender, staticFile, useVideoConfig } from "remotion";
import * as maplibregl from "maplibre-gl";
import type { StyleSpecification } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";

// Configure MapLibre GL v6 ESM worker URL & concurrency once at module load
// so parallel multi-tab Remotion renders never hit Webpack `import.meta.url` / blob worker failures.
let _maplibreWorkerConfigured = false;
function configureMapLibreWorkerOnce(): void {
  if (_maplibreWorkerConfigured) return;
  _maplibreWorkerConfigured = true;
  try {
    if (typeof maplibregl.setWorkerCount === "function") {
      maplibregl.setWorkerCount(1);
    }
    if (typeof maplibregl.setWorkerUrl === "function") {
      maplibregl.setWorkerUrl(staticFile("_maplibre_worker.js"));
    }
  } catch {
    // Fallback to MapLibre default worker resolution if staticFile is unavailable
  }
}
configureMapLibreWorkerOnce();

export const OPENFREEMAP_STYLES = {
  positron: "https://tiles.openfreemap.org/styles/positron",
  liberty: "https://tiles.openfreemap.org/styles/liberty",
  bright: "https://tiles.openfreemap.org/styles/bright",
  dark: "https://tiles.openfreemap.org/styles/dark",
  fiord: "https://tiles.openfreemap.org/styles/fiord",
} as const;

export const AWS_TERRARIUM_DEM_TILES =
  "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png";
export const ESRI_IMAGERY_TILES =
  "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}";
export const ESRI_SHADED_RELIEF_TILES =
  "https://services.arcgisonline.com/ArcGIS/rest/services/World_Shaded_Relief/MapServer/tile/{z}/{y}/{x}";
export const ESRI_TERRAIN_BASE_TILES =
  "https://services.arcgisonline.com/ArcGIS/rest/services/World_Terrain_Base/MapServer/tile/{z}/{y}/{x}";
export const ESRI_OCEAN_BASE_TILES =
  "https://server.arcgisonline.com/ArcGIS/rest/services/Ocean/World_Ocean_Base/MapServer/tile/{z}/{y}/{x}";
export const ESRI_PHYSICAL_TILES =
  "https://server.arcgisonline.com/ArcGIS/rest/services/World_Physical_Map/MapServer/tile/{z}/{y}/{x}";
export const ESRI_DARK_GRAY_TILES =
  "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}";
export const ESRI_LIGHT_GRAY_TILES =
  "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}";
export const ESRI_NATGEO_TILES =
  "https://server.arcgisonline.com/ArcGIS/rest/services/NatGeo_World_Map/MapServer/tile/{z}/{y}/{x}";
export const ESRI_TOPO_TILES =
  "https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}";

export type EditorialMapVariant =
  | "imagery"
  | "shaded_relief"
  | "terrain_base"
  | "ocean_bathymetry"
  | "physical"
  | "dark_gray"
  | "light_gray"
  | "natgeo"
  | "topo";

export interface MapTerrainStyleOptions {
  /** Render the Earth as a 3D sphere at low zoom (MapLibre GL v6 globe projection). */
  globe?: boolean;
  /** Enable real 3D elevation displacement via free AWS Terrarium RGB DEM tiles. */
  terrain3D?: boolean;
  /** Mountain height multiplier when terrain3D is enabled (default 1.5). */
  exaggeration?: number;
  /** Add atmospheric sky/horizon halo (pairs naturally with globe & high pitch). */
  sky?: boolean;
  skyColor?: string;
  horizonColor?: string;
  fogColor?: string;
}

function buildRasterStyle(
  sourceId: string,
  tileUrl: string,
  attribution: string,
  opts: MapTerrainStyleOptions = {},
): StyleSpecification {
  const sources: Record<string, unknown> = {
    [sourceId]: {
      type: "raster",
      tiles: [tileUrl],
      tileSize: 256,
      attribution,
    },
  };
  if (opts.terrain3D) {
    sources["terrain-dem"] = {
      type: "raster-dem",
      tiles: [AWS_TERRARIUM_DEM_TILES],
      tileSize: 256,
      encoding: "terrarium",
      maxzoom: 15,
    };
  }

  const spec: Record<string, unknown> = {
    version: 8,
    sources,
    layers: [
      { id: `${sourceId}-bg`, type: "background", paint: { "background-color": "#060d18" } },
      { id: `${sourceId}-layer`, type: "raster", source: sourceId },
    ],
  };
  if (opts.globe) {
    spec.projection = { type: "globe" };
  }
  if (opts.terrain3D) {
    spec.terrain = {
      source: "terrain-dem",
      exaggeration: Math.max(0.1, opts.exaggeration ?? 1.5),
    };
  }
  if (opts.sky) {
    spec.sky = {
      "sky-color": opts.skyColor ?? "#0b1e38",
      "horizon-color": opts.horizonColor ?? "#6fa8dc",
      "fog-color": opts.fogColor ?? "#0d223d",
      "sky-horizon-blend": 0.55,
      "horizon-fog-blend": 0.5,
      "fog-ground-blend": 0.45,
      "atmosphere-blend": ["interpolate", ["linear"], ["zoom"], 0, 1, 5, 0.85, 8, 0.25],
    };
  }
  return spec as unknown as StyleSpecification;
}

/** Real Esri World Imagery satellite style with optional 3D Globe, Terrarium 3D Terrain DEM, and Sky halo. */
export function createEsriImageryStyle(opts: MapTerrainStyleOptions = {}): StyleSpecification {
  return buildRasterStyle("esri-imagery", ESRI_IMAGERY_TILES, "Powered by Esri", opts);
}

/** Clean Esri physical topography / shaded-relief style for Vox/Johnny Harris editorial overlays & 3D terrain. */
export function createShadedReliefStyle(
  opts: MapTerrainStyleOptions & { variant?: "shaded_relief" | "terrain_base" } = {},
): StyleSpecification {
  const tileUrl = opts.variant === "terrain_base" ? ESRI_TERRAIN_BASE_TILES : ESRI_SHADED_RELIEF_TILES;
  return buildRasterStyle("esri-relief", tileUrl, "Esri, USGS, NOAA", opts);
}

const EDITORIAL_VARIANT_META: Record<EditorialMapVariant, { url: string; attribution: string }> = {
  imagery: { url: ESRI_IMAGERY_TILES, attribution: "Powered by Esri" },
  shaded_relief: { url: ESRI_SHADED_RELIEF_TILES, attribution: "Esri, USGS, NOAA" },
  terrain_base: { url: ESRI_TERRAIN_BASE_TILES, attribution: "Esri, USGS, NOAA" },
  ocean_bathymetry: { url: ESRI_OCEAN_BASE_TILES, attribution: "Esri, GEBCO, NOAA" },
  physical: { url: ESRI_PHYSICAL_TILES, attribution: "Esri, US National Park Service" },
  dark_gray: { url: ESRI_DARK_GRAY_TILES, attribution: "Esri, HERE, Garmin" },
  light_gray: { url: ESRI_LIGHT_GRAY_TILES, attribution: "Esri, HERE, Garmin" },
  natgeo: { url: ESRI_NATGEO_TILES, attribution: "National Geographic, Esri" },
  topo: { url: ESRI_TOPO_TILES, attribution: "Esri, USGS, NOAA" },
};

/** Unified online broadcast basemap builder (ocean bathymetry, dark tactical, light clean, physical atlas, NatGeo, imagery, etc.) with optional 3D Globe + AWS Terrarium 3D Terrain. */
export function createEditorialMapStyle(
  variant: EditorialMapVariant = "physical",
  opts: MapTerrainStyleOptions = {},
): StyleSpecification {
  const meta = EDITORIAL_VARIANT_META[variant] ?? EDITORIAL_VARIANT_META.physical;
  return buildRasterStyle(`esri-${variant}`, meta.url, meta.attribution, opts);
}

/** Keyless, zero-watermark clean online basemaps with ZERO baked foreign-language labels (ideal for Vietnamese/custom typography). */
export const NOLABEL_CLEAN_STYLES: Record<
  "dark_gray" | "light_gray" | "physical" | "ocean_bathymetry",
  StyleSpecification
> = {
  dark_gray: createEditorialMapStyle("dark_gray"),
  light_gray: createEditorialMapStyle("light_gray"),
  physical: createEditorialMapStyle("physical"),
  ocean_bathymetry: createEditorialMapStyle("ocean_bathymetry"),
};

export interface DeterministicGeoJsonLayer {
  id: string;
  data: unknown;
  type: "line" | "circle" | "fill" | "fill-extrusion" | "symbol" | "heatmap";
  paint?: Record<string, unknown>;
  layout?: Record<string, unknown>;
}

export interface DeterministicGeoPin {
  id: string;
  lon: number;
  lat: number;
  anchor?: "center" | "bottom";
  render: (pt: { x: number; y: number }) => React.ReactNode;
}

export interface DeterministicMapProps {
  style: string | StyleSpecification;
  center: [number, number];
  zoom: number;
  pitch?: number;
  bearing?: number;
  maxPitch?: number;
  geojsonLayers?: DeterministicGeoJsonLayer[];
  /** Geo-locked HTML/SVG overlays projected via map.project([lon, lat]) on every frame (0.0px drift). */
  geoPins?: DeterministicGeoPin[];
  attributionText?: string;
  attributionStyle?: React.CSSProperties;
  containerStyle?: React.CSSProperties;
  width?: number;
  height?: number;
  /** Internal WebGL rasterization scale (default 0.6 = ~2.8x faster 3D Globe/Terrain while SVG GeoJSON & geoPins stay razor-sharp 1.0x). */
  renderScale?: number;
  idleTimeoutMs?: number;
}

interface ProjectedSvgItem {
  key: string;
  kind: "path" | "circle";
  d?: string;
  cx?: number;
  cy?: number;
  r?: number;
  fill: string;
  fillOpacity: number;
  stroke: string;
  strokeWidth: number;
  strokeOpacity: number;
  dashArray?: string;
  glow?: boolean;
  haloColor?: string;
  haloWidth?: number;
}

function projectRingToPath(
  map: maplibregl.Map,
  ring: ReadonlyArray<number[]>,
  closePath: boolean,
  coordScale = 1,
): string {
  if (!ring || ring.length < 2) return "";
  const parts: string[] = [];
  for (let i = 0; i < ring.length; i += 1) {
    const c = ring[i];
    if (!Array.isArray(c) || c.length < 2) continue;
    const p = map.project([Number(c[0]), Number(c[1])]);
    if (!Number.isFinite(p.x) || !Number.isFinite(p.y)) continue;
    parts.push(`${parts.length === 0 ? "M" : "L"}${(p.x * coordScale).toFixed(1)} ${(p.y * coordScale).toFixed(1)}`);
  }
  if (parts.length < 2) return "";
  return closePath ? `${parts.join(" ")} Z` : parts.join(" ");
}

function collectGeometries(data: unknown): Array<{ type: string; coordinates: unknown }> {
  if (!data || typeof data !== "object") return [];
  const obj = data as Record<string, unknown>;
  if (obj.type === "FeatureCollection" && Array.isArray(obj.features)) {
    return obj.features.flatMap((f) => collectGeometries(f));
  }
  if (obj.type === "Feature" && obj.geometry) {
    return collectGeometries(obj.geometry);
  }
  if (typeof obj.type === "string" && obj.coordinates !== undefined) {
    return [{ type: obj.type, coordinates: obj.coordinates }];
  }
  return [];
}

/**
 * Deterministic main-thread SVG projection of GeoJSON layers using MapLibre's own
 * 3D Globe / 3D Terrain camera matrix (`map.project`), immune to Webpack 5 Web Worker stalls.
 */
function projectGeoJsonLayersToSvg(
  map: maplibregl.Map,
  layers: DeterministicGeoJsonLayer[],
  coordScale = 1,
): ProjectedSvgItem[] {
  const out: ProjectedSvgItem[] = [];
  for (const layer of layers) {
    const paint = layer.paint ?? {};
    const geoms = collectGeometries(layer.data);
    for (let gi = 0; gi < geoms.length; gi += 1) {
      const g = geoms[gi];
      if (layer.type === "line") {
        const lineColor = String(paint["line-color"] ?? "#38BDF8");
        const lineWidth = Number(paint["line-width"] ?? 3);
        const lineOpacity = Number(paint["line-opacity"] ?? 0.95);
        const rawDash = paint["line-dasharray"];
        const dashArray = Array.isArray(rawDash) ? rawDash.map((n) => Number(n) * lineWidth).join(" ") : undefined;
        const glow = paint["line-glow"] !== false;
        const haloColor = String(paint["line-halo-color"] ?? lineColor);
        const haloWidth = Number(paint["line-halo-width"] ?? lineWidth * 2.8);
        const lines: number[][][] =
          g.type === "LineString"
            ? [g.coordinates as number[][]]
            : g.type === "MultiLineString"
              ? (g.coordinates as number[][][])
              : g.type === "Polygon"
                ? (g.coordinates as number[][][])
                : g.type === "MultiPolygon"
                  ? (g.coordinates as number[][][][]).flat()
                  : [];
        const close = g.type === "Polygon" || g.type === "MultiPolygon";
        const dAll = lines.map((ln) => projectRingToPath(map, ln, close, coordScale)).filter(Boolean).join(" ");
        if (dAll) {
          out.push({
            key: `${layer.id}-${gi}`,
            kind: "path",
            d: dAll,
            fill: "none",
            fillOpacity: 0,
            stroke: lineColor,
            strokeWidth: lineWidth,
            strokeOpacity: lineOpacity,
            dashArray,
            glow,
            haloColor,
            haloWidth,
          });
        }
      } else if (layer.type === "fill" || layer.type === "fill-extrusion") {
        const isExt = layer.type === "fill-extrusion";
        const fillColor = String(paint[isExt ? "fill-extrusion-color" : "fill-color"] ?? "#F59E0B");
        const fillOpacity = Number(paint[isExt ? "fill-extrusion-opacity" : "fill-opacity"] ?? 0.45);
        const outlineColor = String(paint["fill-outline-color"] ?? (isExt ? fillColor : "none"));
        const polys: number[][][][] =
          g.type === "Polygon"
            ? [g.coordinates as number[][][]]
            : g.type === "MultiPolygon"
              ? (g.coordinates as number[][][][])
              : [];
        const dAll = polys
          .flatMap((poly) => poly.map((ring) => projectRingToPath(map, ring, true, coordScale)))
          .filter(Boolean)
          .join(" ");
        if (dAll) {
          out.push({
            key: `${layer.id}-${gi}`,
            kind: "path",
            d: dAll,
            fill: fillColor,
            fillOpacity,
            stroke: outlineColor,
            strokeWidth: isExt ? 2.5 : 0,
            strokeOpacity: isExt ? 0.95 : 0,
          });
        }
      } else if (layer.type === "circle" && g.type === "Point") {
        const c = g.coordinates as number[];
        if (Array.isArray(c) && c.length >= 2) {
          const p = map.project([Number(c[0]), Number(c[1])]);
          if (Number.isFinite(p.x) && Number.isFinite(p.y)) {
            out.push({
              key: `${layer.id}-${gi}`,
              kind: "circle",
              cx: p.x * coordScale,
              cy: p.y * coordScale,
              r: Number(paint["circle-radius"] ?? 6),
              fill: String(paint["circle-color"] ?? "#F59E0B"),
              fillOpacity: Number(paint["circle-opacity"] ?? 0.95),
              stroke: String(paint["circle-stroke-color"] ?? "#FFFFFF"),
              strokeWidth: Number(paint["circle-stroke-width"] ?? 1.5),
              strokeOpacity: 0.95,
            });
          }
        }
      }
    }
  }
  return out;
}

function projectPins(
  map: maplibregl.Map,
  pins: DeterministicGeoPin[],
  coordScale = 1,
): Record<string, { x: number; y: number }> {
  const next: Record<string, { x: number; y: number }> = {};
  for (const pin of pins) {
    const p = map.project([pin.lon, pin.lat]);
    next[pin.id] = { x: p.x * coordScale, y: p.y * coordScale };
  }
  return next;
}

/** Headless-safe MapLibre GL v6 wrapper synced strictly to Remotion frame via delayRender + idle + preserveDrawingBuffer. */
export const DeterministicMap: React.FC<DeterministicMapProps> = ({
  style,
  center,
  zoom,
  pitch = 0,
  bearing = 0,
  maxPitch = 85,
  geojsonLayers = [],
  geoPins = [],
  attributionText,
  attributionStyle,
  containerStyle,
  width: propWidth,
  height: propHeight,
  renderScale: propRenderScale = 0.6,
  idleTimeoutMs = 6000,
}) => {
  const { width: compWidth, height: compHeight } = useVideoConfig();
  const mapWidth = propWidth ?? compWidth;
  const mapHeight = propHeight ?? compHeight;
  const rScale = Math.max(0.35, Math.min(1, propRenderScale));
  const invScale = 1 / rScale;
  const glWidth = Math.max(120, Math.round(mapWidth * rScale));
  const glHeight = Math.max(120, Math.round(mapHeight * rScale));
  const effZoom = Math.max(0.2, zoom + Math.log2(rScale));
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const readyRef = useRef(false);
  const lastCamKeyRef = useRef("");
  const lastTileBucketRef = useRef("");
  const layersRef = useRef(geojsonLayers);
  const pinsRef = useRef(geoPins);
  layersRef.current = geojsonLayers;
  pinsRef.current = geoPins;
  const [pinCoords, setPinCoords] = useState<Record<string, { x: number; y: number }>>({});
  const [svgItems, setSvgItems] = useState<ProjectedSvgItem[]>([]);

  const lon = center[0];
  const lat = center[1];
  const camKey = `${lon.toFixed(5)}|${lat.toFixed(5)}|${effZoom.toFixed(4)}|${pitch.toFixed(2)}|${bearing.toFixed(2)}`;
  const tileBucket = `${Math.floor(effZoom)}|${Math.round(lon / 8)}|${Math.round(lat / 8)}`;

  const syncOverlays = (map: maplibregl.Map, curLayers: DeterministicGeoJsonLayer[], curPins: DeterministicGeoPin[]) => {
    try {
      setSvgItems(curLayers.length > 0 ? projectGeoJsonLayersToSvg(map, curLayers, invScale) : []);
      setPinCoords(curPins.length > 0 ? projectPins(map, curPins, invScale) : {});
    } catch {
      // ignore projection errors before layout
    }
  };

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return undefined;
    const handle = delayRender("DeterministicMap mount");
    let finished = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const done = () => {
      if (finished) return;
      finished = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      continueRender(handle);
    };
    const flushAndDone = () => {
      if (finished) return;
      requestAnimationFrame(() => {
        if (finished) return;
        requestAnimationFrame(() => {
          done();
        });
      });
    };

    const map = new maplibregl.Map({
      container: el,
      style,
      center: [lon, lat],
      zoom: effZoom,
      pitch,
      bearing,
      maxPitch,
      pixelRatio: 1,
      interactive: false,
      fadeDuration: 0,
      attributionControl: false,
      canvasContextAttributes: { preserveDrawingBuffer: true },
    } as maplibregl.MapOptions);
    mapRef.current = map;
    lastCamKeyRef.current = camKey;
    lastTileBucketRef.current = tileBucket;

    timer = setTimeout(() => {
      map.resize();
      readyRef.current = true;
      syncOverlays(map, layersRef.current, pinsRef.current);
      flushAndDone();
    }, idleTimeoutMs);

    map.once("idle", () => {
      map.resize();
      map.jumpTo({ center: [lon, lat], zoom: effZoom, pitch, bearing });
      readyRef.current = true;
      syncOverlays(map, layersRef.current, pinsRef.current);
      flushAndDone();
    });

    return () => {
      done();
      readyRef.current = false;
      mapRef.current = null;
      map.remove();
    };
    // Mount once per style instance; camera & overlays update deterministically below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [style]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || !readyRef.current) return undefined;
    const camChanged = lastCamKeyRef.current !== camKey;
    lastCamKeyRef.current = camKey;

    if (!camChanged) {
      syncOverlays(map, geojsonLayers, geoPins);
      return undefined;
    }

    const needsTileSettle = lastTileBucketRef.current !== tileBucket;
    lastTileBucketRef.current = tileBucket;

    const handle = delayRender("DeterministicMap frame");
    let finished = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const done = () => {
      if (finished) return;
      finished = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      continueRender(handle);
    };
    const flushAndDone = () => {
      if (finished) return;
      requestAnimationFrame(() => {
        if (finished) return;
        requestAnimationFrame(() => {
          done();
        });
      });
    };
    map.jumpTo({ center: [lon, lat], zoom: effZoom, pitch, bearing });
    syncOverlays(map, geojsonLayers, geoPins);

    let tilesReady = false;
    try {
      tilesReady = typeof map.areTilesLoaded === "function" ? map.areTilesLoaded() : !needsTileSettle;
    } catch {
      tilesReady = !needsTileSettle;
    }
    const waitForIdle = needsTileSettle || !tilesReady;
    const waitMs = waitForIdle
      ? Math.max(4000, Math.min(idleTimeoutMs, 8000))
      : Math.max(2500, Math.min(idleTimeoutMs, 4000));
    timer = setTimeout(() => {
      syncOverlays(map, geojsonLayers, geoPins);
      flushAndDone();
    }, waitMs);

    if (waitForIdle) {
      map.once("idle", () => {
        syncOverlays(map, geojsonLayers, geoPins);
        flushAndDone();
      });
    } else {
      map.triggerRepaint();
      map.once("render", () => {
        syncOverlays(map, geojsonLayers, geoPins);
        flushAndDone();
      });
    }

    return () => {
      done();
    };
  }, [camKey, tileBucket, lon, lat, effZoom, pitch, bearing, geojsonLayers, geoPins, idleTimeoutMs]);

  return (
    <div style={{ position: "relative", width: mapWidth, height: mapHeight, overflow: "hidden", ...containerStyle }}>
      <div
        ref={containerRef}
        style={{
          position: "absolute",
          left: 0,
          top: 0,
          width: glWidth,
          height: glHeight,
          transformOrigin: "0 0",
          transform: rScale < 0.999 ? `scale(${invScale.toFixed(6)})` : undefined,
        }}
      />
      {svgItems.length > 0 ? (
        <svg
          width={mapWidth}
          height={mapHeight}
          viewBox={`0 0 ${mapWidth} ${mapHeight}`}
          style={{ position: "absolute", left: 0, top: 0, pointerEvents: "none" }}
        >
          <defs>
            <filter id="oneallMapGlow" x="-30%" y="-30%" width="160%" height="160%">
              <feGaussianBlur stdDeviation="5" result="blur" />
              <feMerge>
                <feMergeNode in="blur" />
                <feMergeNode in="SourceGraphic" />
              </feMerge>
            </filter>
          </defs>
          {svgItems.map((it) =>
            it.kind === "circle" ? (
              <g key={it.key}>
                <circle
                  cx={it.cx}
                  cy={it.cy}
                  r={(it.r ?? 6) * 2.2}
                  fill={it.fill}
                  fillOpacity={it.fillOpacity * 0.28}
                  filter="url(#oneallMapGlow)"
                />
                <circle
                  cx={it.cx}
                  cy={it.cy}
                  r={it.r}
                  fill={it.fill}
                  fillOpacity={it.fillOpacity}
                  stroke={it.stroke}
                  strokeWidth={it.strokeWidth}
                  strokeOpacity={it.strokeOpacity}
                />
              </g>
            ) : (
              <g key={it.key}>
                {it.glow && it.stroke !== "none" && it.strokeWidth > 0 ? (
                  <path
                    d={it.d}
                    fill="none"
                    stroke={it.haloColor ?? it.stroke}
                    strokeWidth={it.haloWidth ?? it.strokeWidth * 2.8}
                    strokeOpacity={it.strokeOpacity * 0.34}
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    filter="url(#oneallMapGlow)"
                  />
                ) : null}
                <path
                  d={it.d}
                  fill={it.fill}
                  fillOpacity={it.fillOpacity}
                  fillRule="evenodd"
                  stroke={it.stroke}
                  strokeWidth={it.strokeWidth}
                  strokeOpacity={it.strokeOpacity}
                  strokeDasharray={it.dashArray}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              </g>
            ),
          )}
        </svg>
      ) : null}
      {geoPins.length > 0 ? (
        <div style={{ position: "absolute", inset: 0, pointerEvents: "none" }}>
          {geoPins.map((pin) => {
            const pt = pinCoords[pin.id];
            if (!pt) return null;
            const translate = pin.anchor === "bottom" ? "translate(-50%, -100%)" : "translate(-50%, -50%)";
            return (
              <div
                key={pin.id}
                style={{
                  position: "absolute",
                  left: `${pt.x.toFixed(2)}px`,
                  top: `${pt.y.toFixed(2)}px`,
                  transform: translate,
                  pointerEvents: "none",
                }}
              >
                {pin.render(pt)}
              </div>
            );
          })}
        </div>
      ) : null}
      {attributionText ? (
        <div
          style={{
            position: "absolute",
            right: 12,
            bottom: 10,
            padding: "3px 8px",
            borderRadius: 4,
            backgroundColor: "rgba(0,0,0,0.48)",
            color: "#F8FAFC",
            fontSize: 13,
            fontFamily: "sans-serif",
            pointerEvents: "none",
            ...attributionStyle,
          }}
        >
          {attributionText}
        </div>
      ) : null}
    </div>
  );
};
