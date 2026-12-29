import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { execFileSync } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { bundle } from "@remotion/bundler";
import { makeCancelSignal, openBrowser, renderMedia, renderStill, selectComposition } from "@remotion/renderer";

const ROOT = process.env.ONEALL_REMOTION_BASE || path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_ENTRY = path.join(ROOT, "src", "index.ts");
const PRO_JS_PACKAGES = [
  "maplibre-gl",
  "roughjs",
  "shiki",
  "codehike",
  "d3",
  "echarts",
  "gsap",
  "playwright-core",
  "tailwindcss",
  "matter-js",
  "world-atlas",
  "topojson-client",
  "@react-three/drei",
  "@react-three/postprocessing",
  "flubber",
  "katex",
  "lucide-react",
];

const SCENE_EXTS = new Set([".ts", ".tsx", ".json", ".glsl", ".css"]);

const WEBPACK_CACHE_DIR = "/tmp/oneall_webpack_cache";

function withStudioAliases(cfg) {
  try {
    fs.mkdirSync(WEBPACK_CACHE_DIR, { recursive: true });
  } catch {
    // ignore if read-only
  }
  return {
    ...cfg,
    cache: {
      type: "filesystem",
      cacheDirectory: WEBPACK_CACHE_DIR,
    },
    resolve: {
      ...(cfg.resolve || {}),
      alias: {
        ...((cfg.resolve && cfg.resolve.alias) || {}),
        "@primitives": path.join(ROOT, "src", "primitives"),
      },
    },
  };
}

function copyTree(srcDir, dstDir) {
  if (!srcDir || !fs.existsSync(srcDir)) return;
  fs.mkdirSync(dstDir, { recursive: true });
  for (const ent of fs.readdirSync(srcDir, { withFileTypes: true })) {
    const srcPath = path.join(srcDir, ent.name);
    const dstPath = path.join(dstDir, ent.name);
    if (ent.isDirectory()) {
      copyTree(srcPath, dstPath);
    } else if (ent.isFile() && SCENE_EXTS.has(path.extname(ent.name).toLowerCase())) {
      fs.copyFileSync(srcPath, dstPath);
    }
  }
}

function parseArgs(argv) {
  const out = { _: [] };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a.startsWith("--")) {
      const key = a.slice(2);
      const val = argv[i + 1] && !argv[i + 1].startsWith("--") ? argv[++i] : "true";
      out[key] = val;
    } else {
      out._.push(a);
    }
  }
  return out;
}

function runPreflight(args) {
  const tmpDir = path.join(ROOT, "src", "_project_tmp");
  fs.rmSync(tmpDir, { recursive: true, force: true });
  const scenesDir = args["scenes-dir"];
  if (scenesDir && fs.existsSync(scenesDir)) {
    copyTree(scenesDir, tmpDir);
  }
  try {
    execFileSync("npx", ["tsc", "--noEmit", "-p", path.join(ROOT, "tsconfig.json")], {
      cwd: ROOT,
      encoding: "utf8",
      stdio: "pipe",
    });
    return { ok: true, errors: [] };
  } catch (err) {
    const raw = `${err.stdout || ""}\n${err.stderr || ""}`.trim();
    const errors = raw.split(/\r?\n/).filter(Boolean).slice(0, 40);
    return { ok: false, errors };
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}

function ensureMapLibreWorker(publicDir) {
  if (!publicDir || !fs.existsSync(publicDir)) return false;
  const distDir = path.join(ROOT, "node_modules", "maplibre-gl", "dist");
  const candidates = ["maplibre-gl-worker.mjs", "maplibre-gl-worker.js", "maplibre-gl-csp-worker.js"];
  for (const name of candidates) {
    const src = path.join(distDir, name);
    if (!fs.existsSync(src)) continue;
    const dst = path.join(publicDir, "_maplibre_worker.js");
    try {
      const srcStat = fs.statSync(src);
      const dstStat = fs.existsSync(dst) ? fs.statSync(dst) : null;
      if (!dstStat || dstStat.size !== srcStat.size) {
        fs.copyFileSync(src, dst);
      }
      return true;
    } catch {
      return false;
    }
  }
  return false;
}

async function bundleCustomSceneTsx(sceneTsxPath, publicDir) {
  const dynName = `_dyn_${process.pid}_${Date.now()}_${Math.random().toString(16).slice(2, 8)}`;
  const dynDir = path.join(ROOT, "src", dynName);
  fs.mkdirSync(dynDir, { recursive: true });
  try {
    fs.copyFileSync(sceneTsxPath, path.join(dynDir, "CustomScene.tsx"));
    const rootSrc = `import React from "react";
import { Composition } from "remotion";
import * as CustomMod from "./CustomScene";

const resolved =
  (CustomMod as Record<string, unknown>).default ||
  (CustomMod as Record<string, unknown>).Scene ||
  (CustomMod as Record<string, unknown>).StudioScene ||
  Object.values(CustomMod).find((v) => typeof v === "function");

const SceneComponent = (resolved as React.FC<Record<string, unknown>>) || (() => null);

export const RemotionRoot: React.FC = () => (
  <Composition
    id="StudioScene"
    component={SceneComponent}
    durationInFrames={90}
    fps={30}
    width={540}
    height={960}
    defaultProps={{ width: 540, height: 960, fps: 30, durationInFrames: 90, scene: {} }}
    calculateMetadata={({ props }) => {
      const typed = props as Record<string, unknown>;
      return {
        width: Math.max(120, Number(typed.width ?? 540)),
        height: Math.max(120, Number(typed.height ?? 960)),
        fps: Math.max(1, Number(typed.fps ?? 30)),
        durationInFrames: Math.max(1, Number(typed.durationInFrames ?? 90)),
      };
    }}
  />
);
`;
    const indexSrc = `import { registerRoot } from "remotion";
import { RemotionRoot } from "./Root";
registerRoot(RemotionRoot);
`;
    fs.writeFileSync(path.join(dynDir, "Root.tsx"), rootSrc, "utf8");
    fs.writeFileSync(path.join(dynDir, "index.ts"), indexSrc, "utf8");
    const hasPublic = publicDir && fs.existsSync(publicDir);
    if (hasPublic) ensureMapLibreWorker(publicDir);
    return await bundle({
      entryPoint: path.join(dynDir, "index.ts"),
      ...(hasPublic ? { publicDir } : {}),
      webpackOverride: withStudioAliases,
    });
  } finally {
    fs.rmSync(dynDir, { recursive: true, force: true });
  }
}

function findRemotionChrome() {
  const searchRoots = [
    path.join(ROOT, "node_modules", ".remotion"),
    path.join(os.homedir(), ".cache", "remotion"),
  ];
  const candidates = ["chrome-headless-shell", "chrome"];
  function walk(dir) {
    if (!fs.existsSync(dir)) return null;
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) {
        const hit = walk(full);
        if (hit) return hit;
      } else if (ent.isFile() && candidates.includes(ent.name)) {
        try {
          fs.accessSync(full, fs.constants.X_OK);
          return full;
        } catch {
          // ignore non-executable match
        }
      }
    }
    return null;
  }
  for (const r of searchRoots) {
    const found = walk(r);
    if (found) return found;
  }
  throw new Error("Could not locate Remotion Chrome binary in node_modules/.remotion");
}

async function ensureBundle(entry, existingServeUrl, sceneTsxPath, publicDir) {
  if (existingServeUrl) return existingServeUrl;
  if (sceneTsxPath) return bundleCustomSceneTsx(sceneTsxPath, publicDir);
  const hasPublic = publicDir && fs.existsSync(publicDir);
  if (hasPublic) ensureMapLibreWorker(publicDir);
  return bundle({
    entryPoint: entry || DEFAULT_ENTRY,
    ...(hasPublic ? { publicDir } : {}),
    enableCaching: true,
    webpackOverride: withStudioAliases,
  });
}

async function bundleProject(scenesDir, publicDir, extraEntryRel = null, outDir = null) {
  // Deterministic staging directory enables Webpack 5 filesystem cache hits across patch_text iterations.
  const dynDir = path.join(ROOT, "src", "_active_proj");
  fs.rmSync(dynDir, { recursive: true, force: true });
  fs.mkdirSync(dynDir, { recursive: true });
  try {
    // Preserve exact filenames & nested modules so _art_bible.ts / _models/* / _beats/* import cleanly.
    copyTree(scenesDir, dynDir);
    const entries =
      scenesDir && fs.existsSync(scenesDir)
        ? fs
            .readdirSync(scenesDir, { withFileTypes: true })
            .filter((e) => e.isFile() && e.name.endsWith(".tsx") && !e.name.startsWith("_"))
            .map((e) => e.name)
            .sort()
        : [];
    const imports = [`import { StudioScene } from "../StudioScene";`];
    const compositions = [
      `<Composition
      id="StudioScene"
      component={StudioScene as unknown as React.FC<Record<string, unknown>>}
      durationInFrames={90}
      fps={30}
      width={540}
      height={960}
      defaultProps={{ width: 540, height: 960, fps: 30, durationInFrames: 90, scene: {} }}
      calculateMetadata={({ props }) => {
        const typed = props as Record<string, unknown>;
        return {
          width: Math.max(120, Number(typed.width ?? 540)),
          height: Math.max(120, Number(typed.height ?? 960)),
          fps: Math.max(1, Number(typed.fps ?? 30)),
          durationInFrames: Math.max(1, Number(typed.durationInFrames ?? 90)),
        };
      }}
    />`,
    ];
    const sceneIds = [];
    for (let i = 0; i < entries.length; i += 1) {
      const file = entries[i];
      const sceneId = path.basename(file, ".tsx");
      // Remotion Composition IDs allow [a-zA-Z0-9-].
      const compId = sceneId.replace(/[^a-zA-Z0-9-]/g, "-");
      const alias = `Mod_${i}`;
      imports.push(`import * as ${alias} from "./${sceneId}";`);
      compositions.push(`{(() => {
      const mod = ${alias} as Record<string, unknown>;
      const resolved = mod.default || mod.Scene || mod.StudioScene || Object.values(mod).find((v) => typeof v === "function");
      const Comp = (resolved as React.FC<Record<string, unknown>>) || (() => null);
      return (
        <Composition
          id="${compId}"
          component={withDomProbe(Comp)}
          durationInFrames={90}
          fps={30}
          width={540}
          height={960}
          defaultProps={{ width: 540, height: 960, fps: 30, durationInFrames: 90, scene: {} }}
          calculateMetadata={({ props }) => {
            const typed = props as Record<string, unknown>;
            return {
              width: Math.max(120, Number(typed.width ?? 540)),
              height: Math.max(120, Number(typed.height ?? 960)),
              fps: Math.max(1, Number(typed.fps ?? 30)),
              durationInFrames: Math.max(1, Number(typed.durationInFrames ?? 90)),
            };
          }}
        />
      );
    })()}`);
      sceneIds.push(compId);
    }

    if (extraEntryRel) {
      const normRel = path.posix.normalize(String(extraEntryRel).replace(/\\/g, "/")).replace(/^\/+/, "");
      if (normRel.startsWith("..") || !normRel.toLowerCase().endsWith(".tsx")) {
        throw new Error(`Invalid extra-entry path: ${extraEntryRel}`);
      }
      const targetFull = path.join(dynDir, normRel);
      if (!targetFull.startsWith(dynDir + path.sep) || !fs.existsSync(targetFull)) {
        throw new Error(`Look-dev entry not found inside scenes_src/: ${normRel}`);
      }
      const importRel = normRel.replace(/\.tsx$/i, "");
      imports.push(`import * as LookDevMod from "./${importRel}";`);
      compositions.push(`{(() => {
      const mod = LookDevMod as Record<string, unknown>;
      const resolved = mod.default || mod.LookDev || mod.Model || mod.Scene || Object.values(mod).find((v) => typeof v === "function");
      const Comp = (resolved as React.FC<Record<string, unknown>>) || (() => null);
      return (
        <Composition
          id="LookDevTarget"
          component={withDomProbe(Comp)}
          durationInFrames={120}
          fps={30}
          width={1080}
          height={1920}
          defaultProps={{ width: 1080, height: 1920, fps: 30, durationInFrames: 120, scene: {} }}
          calculateMetadata={({ props }) => {
            const typed = props as Record<string, unknown>;
            return {
              width: Math.max(120, Number(typed.width ?? 1080)),
              height: Math.max(120, Number(typed.height ?? 1920)),
              fps: Math.max(1, Number(typed.fps ?? 30)),
              durationInFrames: Math.max(1, Number(typed.durationInFrames ?? 120)),
            };
          }}
        />
      );
    })()}`);
      sceneIds.push("LookDevTarget");
    }

    const rootSrc = `import React from "react";
import { Composition } from "remotion";
${imports.join("\n")}

const OneAllDomProbe: React.FC<{ comp: React.FC<Record<string, unknown>>; passProps: Record<string, unknown> }> = ({ comp: Target, passProps }) => {
  const rootRef = React.useRef<HTMLDivElement | null>(null);
  React.useLayoutEffect(() => {
    if (!passProps.__oneallDomAudit || !rootRef.current) return;
    try {
      const rootEl = rootRef.current;
      const rootRect = rootEl.getBoundingClientRect();
      const compW = Math.max(1, Number(passProps.width ?? rootRect.width ?? 1080));
      const compH = Math.max(1, Number(passProps.height ?? rootRect.height ?? 1920));
      const sx = rootRect.width > 0 ? compW / rootRect.width : 1;
      const sy = rootRect.height > 0 ? compH / rootRect.height : 1;
      const candidates = Array.from(rootEl.querySelectorAll("div,span,p,h1,h2,h3,h4,li,text,tspan"));
      const boxes: Array<{ el: Element; text: string; x: number; y: number; w: number; h: number; color: string; fontSize: number; inMovingWorld: boolean }> = [];
      for (const el of candidates) {
        if (boxes.length >= 36) break;
        if (el.closest('[data-oneall-ignore-probe="true"], [data-in-transition="true"]')) continue;
        let directText = "";
        for (const child of Array.from(el.childNodes)) {
          if (child.nodeType === 3 && child.textContent) directText += child.textContent;
        }
        const trimmed = directText.trim();
        if (!trimmed) continue;
        const st = window.getComputedStyle(el);
        if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) <= 0.05) continue;
        const r = el.getBoundingClientRect();
        const w = r.width * sx;
        const h = r.height * sy;
        if (w <= 4 || h <= 4) continue;
        const x = (r.left - rootRect.left) * sx;
        const y = (r.top - rootRect.top) * sy;
        const visX = Math.max(0, Math.min(compW, x + w) - Math.max(0, x));
        const visY = Math.max(0, Math.min(compH, y + h) - Math.max(0, y));
        const visibleFraction = w * h > 0 ? (visX * visY) / (w * h) : 0;
        if (visibleFraction < 0.25) continue;
        const isSvgText = el.tagName.toLowerCase() === "text" || el.tagName.toLowerCase() === "tspan";
        const inMovingWorld = Boolean(el.closest('[data-oneall-world-moving="true"]'));
        boxes.push({
          el,
          text: trimmed.slice(0, 36),
          x: Math.round(x * 10) / 10,
          y: Math.round(y * 10) / 10,
          w: Math.round(w * 10) / 10,
          h: Math.round(h * 10) / 10,
          color: isSvgText ? (st.fill || st.color || "") : (st.color || st.fill || ""),
          fontSize: parseFloat(st.fontSize) || 0,
          inMovingWorld,
        });
      }
      const overlaps: Array<{ a: string; b: string; iou: number }> = [];
      for (let i = 0; i < boxes.length && overlaps.length < 8; i++) {
        for (let j = i + 1; j < boxes.length && overlaps.length < 8; j++) {
          const A = boxes[i];
          const B = boxes[j];
          if (A.el.contains(B.el) || B.el.contains(A.el)) continue;
          const ix = Math.max(0, Math.min(A.x + A.w, B.x + B.w) - Math.max(A.x, B.x));
          const iy = Math.max(0, Math.min(A.y + A.h, B.y + B.h) - Math.max(A.y, B.y));
          const inter = ix * iy;
          if (inter <= 0) continue;
          const union = A.w * A.h + B.w * B.h - inter;
          const iou = union > 0 ? inter / union : 0;
          if (iou > 0.12) overlaps.push({ a: A.text.slice(0, 20), b: B.text.slice(0, 20), iou: Math.round(iou * 100) / 100 });
        }
      }
      const sz = passProps.__oneallSafeZone as { left?: number; top?: number; right?: number; bottom?: number; captionTop?: number } | undefined;
      const safe_zone_overflows: Array<{ text: string; edge: string }> = [];
      const caption_zone_collisions: Array<{ text: string }> = [];
      if (sz) {
        const sLeft = Number(sz.left ?? 0);
        const sTop = Number(sz.top ?? 0);
        const sRight = compW - Number(sz.right ?? 0);
        const sBottom = compH - Number(sz.bottom ?? 0);
        const capTop = Number(sz.captionTop ?? 0);
        for (const b of boxes) {
          if (b.fontSize < 14) continue;
          if (!b.inMovingWorld && safe_zone_overflows.length < 8) {
            if (b.x < sLeft - 10) safe_zone_overflows.push({ text: b.text.slice(0, 24), edge: "left" });
            else if (b.x + b.w > sRight + 10) safe_zone_overflows.push({ text: b.text.slice(0, 24), edge: "right" });
            else if (b.y < sTop - 10) safe_zone_overflows.push({ text: b.text.slice(0, 24), edge: "top" });
            else if (b.y + b.h > sBottom + 10) safe_zone_overflows.push({ text: b.text.slice(0, 24), edge: "bottom" });
          }
          if (capTop > 0 && caption_zone_collisions.length < 8) {
            if (b.y + b.h > capTop + 8 && b.y < sBottom - 4) {
              caption_zone_collisions.push({ text: b.text.slice(0, 24) });
            }
          }
        }
      }
      const broken_media: Array<{ tag: string; src: string }> = [];
      for (const img of Array.from(rootEl.querySelectorAll("img"))) {
        if (broken_media.length < 8 && img.complete && img.naturalWidth === 0) {
          broken_media.push({ tag: "img", src: String(img.getAttribute("src") || "").slice(0, 80) });
        }
      }
      for (const vid of Array.from(rootEl.querySelectorAll("video"))) {
        if (broken_media.length < 8 && vid.error) {
          broken_media.push({ tag: "video", src: String(vid.getAttribute("src") || "").slice(0, 80) });
        }
      }
      const payload = {
        comp_width: compW,
        comp_height: compH,
        text_boxes: boxes.map(({ text, x, y, w, h, color, fontSize }) => ({ text, x, y, w, h, color, fontSize })),
        overlaps,
        safe_zone_overflows,
        caption_zone_collisions,
        broken_media,
      };
      console.info("__ONEALL_DOM_AUDIT__" + JSON.stringify(payload));
    } catch {
      // Never break preview rendering on probe edge cases.
    }
  });
  if (!passProps.__oneallDomAudit) {
    return <Target {...passProps} />;
  }
  return (
    <div ref={rootRef} style={{ position: "relative", width: "100%", height: "100%" }}>
      <Target {...passProps} />
    </div>
  );
};

const withDomProbe = (Target: React.FC<Record<string, unknown>>): React.FC<Record<string, unknown>> =>
  (p) => <OneAllDomProbe comp={Target} passProps={p} />;

export const RemotionRoot: React.FC = () => (
  <>
    ${compositions.join("\n    ")}
  </>
);
`;
    const indexSrc = `import { registerRoot } from "remotion";
import { RemotionRoot } from "./Root";
registerRoot(RemotionRoot);
`;
    fs.writeFileSync(path.join(dynDir, "Root.tsx"), rootSrc, "utf8");
    fs.writeFileSync(path.join(dynDir, "index.ts"), indexSrc, "utf8");
    const hasPublic = publicDir && fs.existsSync(publicDir);
    if (hasPublic) ensureMapLibreWorker(publicDir);
    if (outDir) fs.mkdirSync(outDir, { recursive: true });
    const serveUrl = await bundle({
      entryPoint: path.join(dynDir, "index.ts"),
      ...(hasPublic ? { publicDir } : {}),
      ...(outDir ? { outDir } : {}),
      enableCaching: true,
      webpackOverride: withStudioAliases,
    });
    return {
      ok: true,
      serve_url: serveUrl,
      compositions: ["StudioScene", ...sceneIds],
      public_dir_mounted: Boolean(hasPublic),
      cached_out_dir: outDir || null,
    };
  } finally {
    fs.rmSync(dynDir, { recursive: true, force: true });
  }
}

async function runBundle(args) {
  const publicDir = args["public-dir"] || null;
  const serveUrl = await ensureBundle(
    args.entry || DEFAULT_ENTRY,
    null,
    args["scene-tsx"] || null,
    publicDir,
  );
  return {
    ok: true,
    serve_url: serveUrl,
    custom_tsx: Boolean(args["scene-tsx"]),
    public_dir_mounted: Boolean(publicDir && fs.existsSync(publicDir)),
  };
}

function snapRenderScale(requestedScale, compW, compH) {
  if (!Number.isFinite(requestedScale) || Math.abs(requestedScale - 1) < 1e-3) return 1;
  if (Math.abs(requestedScale - 2) < 1e-3) return 2;
  const candidates = [1 / 6, 1 / 4, 1 / 3, 1 / 2, 2 / 3, 3 / 4, 1, 2];
  const valid = candidates.filter((s) => {
    const rw = compW * s;
    const rh = compH * s;
    return Math.abs(rw - Math.round(rw)) < 1e-4 && Math.abs(rh - Math.round(rh)) < 1e-4 && Math.round(rw) % 2 === 0 && Math.round(rh) % 2 === 0;
  });
  if (valid.length === 0) return 1;
  let best = valid[0];
  for (const s of valid) {
    if (Math.abs(s - requestedScale) < Math.abs(best - requestedScale)) best = s;
  }
  return best;
}

async function runStills(args) {
  const t0 = Date.now();
  const props = JSON.parse(fs.readFileSync(args["props-file"], "utf8"));
  const outDir = args["out-dir"];
  fs.mkdirSync(outDir, { recursive: true });
  const frames = String(args.frames || "0")
    .split(",")
    .map((s) => Number(s.trim()))
    .filter((n) => Number.isFinite(n) && n >= 0);
  const serveUrl = await ensureBundle(
    args.entry || DEFAULT_ENTRY,
    args["serve-url"] || null,
    args["scene-tsx"] || null,
    args["public-dir"] || null,
  );
  const gl = args.gl === "angle-egl" ? "angle-egl" : "swangle";
  const chromeMode = args["chrome-mode"] === "chrome-for-testing" ? "chrome-for-testing" : "headless-shell";
  const chromiumOptions = {
    gl,
    enableMultiProcessOnLinux: true,
    headless: true,
  };
  const browser = await openBrowser("chrome", {
    chromeMode,
    chromiumOptions,
  });
  const outputs = [];
  const domAudits = {};
  let scale = 1;
  try {
    const composition = await selectComposition({
      serveUrl,
      id: args.composition || "StudioScene",
      inputProps: props,
      chromeMode,
      puppeteerInstance: browser,
    });
    const requestedScale = args.scale !== undefined ? Math.max(0.1, Math.min(4, Number(args.scale) || 1)) : 1;
    scale = snapRenderScale(requestedScale, composition.width, composition.height);
    const stillFormat = args["image-format"] === "png" ? "png" : "jpeg";
    const stillExt = stillFormat === "png" ? "png" : "jpg";
    const stillJpegQuality = Math.max(60, Math.min(100, Number(args["jpeg-quality"] || 92)));
    for (const f of frames) {
      const safeFrame = Math.min(Math.max(0, Math.round(f)), Math.max(0, composition.durationInFrames - 1));
      const output = path.join(outDir, `frame_${safeFrame}.${stillExt}`);
      let lastAudit = null;
      await renderStill({
        composition,
        serveUrl,
        output,
        frame: safeFrame,
        inputProps: props,
        imageFormat: stillFormat,
        ...(stillFormat === "jpeg" ? { jpegQuality: stillJpegQuality } : {}),
        ...(scale !== 1 ? { scale } : {}),
        chromeMode,
        puppeteerInstance: browser,
        onBrowserLog: (log) => {
          const msg = String(log?.text || "");
          const marker = "__ONEALL_DOM_AUDIT__";
          const idx = msg.indexOf(marker);
          if (idx !== -1) {
            try {
              lastAudit = JSON.parse(msg.slice(idx + marker.length));
            } catch {
              // ignore malformed log chunk
            }
          }
        },
      });
      if (lastAudit) domAudits[String(safeFrame)] = lastAudit;
      outputs.push(output);
    }
  } finally {
    try {
      await browser.close({ silent: true });
    } catch {
      // ignore close errors
    }
  }
  return { ok: true, outputs, dom_audits: domAudits, scale, gl, chrome_mode: chromeMode, duration_ms: Date.now() - t0 };
}

async function runRender(args) {
  const t0 = Date.now();
  const props = JSON.parse(fs.readFileSync(args["props-file"], "utf8"));
  const outMp4 = args["out-mp4"];
  fs.mkdirSync(path.dirname(outMp4), { recursive: true });
  const serveUrl = await ensureBundle(
    args.entry || DEFAULT_ENTRY,
    args["serve-url"] || null,
    args["scene-tsx"] || null,
    args["public-dir"] || null,
  );
  const requestedGl = args.gl === "angle-egl" ? "angle-egl" : "swangle";
  const requestedChromeMode =
    args["chrome-mode"] === "chrome-for-testing" ? "chrome-for-testing" : "headless-shell";
  const chosenCodec = args.codec === "h264-ts" ? "h264-ts" : "h264";
  const scale = args.scale !== undefined ? Math.max(0.1, Math.min(4, Number(args.scale) || 1)) : 1;

  async function doRender(glMode, chromeModeVal) {
    const chromiumOptions = {
      gl: glMode,
      enableMultiProcessOnLinux: true,
      headless: true,
    };
    const composition = await selectComposition({
      serveUrl,
      id: args.composition || "StudioScene",
      inputProps: props,
      chromeMode: chromeModeVal,
      chromiumOptions,
    });
    const maxCores = Math.max(1, os.cpus().length);
    const isHardwareGpu = glMode === "angle-egl" || chromeModeVal === "chrome-for-testing";
    // Headless NVIDIA EGL races compositor buffers at concurrency > 1.
    // On CPU SwiftShader (swangle), cap auto concurrency at 2 tabs to prevent WebGL contention & dropped frames
    // while 12-way Matrix runners provide full cluster parallelism.
    const safeConcurrency = isHardwareGpu
      ? 1
      : args.concurrency && args.concurrency !== "auto"
        ? Math.max(1, Math.min(Number(args.concurrency), maxCores))
        : Math.max(1, Math.min(2, maxCores));
    const rawScale = scale;
    const effScale = snapRenderScale(rawScale, composition.width, composition.height);
    const explicitFormat =
      args["image-format"] === "jpeg" || args["image-format"] === "png"
        ? args["image-format"]
        : null;
    const chosenImageFormat = explicitFormat ?? "jpeg";
    const jpegQuality = Math.max(50, Math.min(100, Number(args["jpeg-quality"] || 92)));
    let lastLogged = -50;
    let lastRendered = 0;
    const renderT0 = Date.now();
    let lastProgressMs = renderT0;
    const timeoutLimitS = Math.max(60, Number(args["timeout-s"] || (isHardwareGpu ? 360 : 300)));
    const { cancelSignal, cancel } = makeCancelSignal();
    let watchdogError = null;
    const rangeStart = args["start-frame"] !== undefined ? Number(args["start-frame"]) : 0;
    const rangeEnd =
      args["end-frame"] !== undefined
        ? Number(args["end-frame"])
        : Math.max(0, composition.durationInFrames - 1);
    const totalChunkFrames = Math.max(1, rangeEnd - rangeStart + 1);
    const opts = {
      composition,
      serveUrl,
      outputLocation: outMp4,
      codec: chosenCodec,
      pixelFormat: "yuv420p",
      crf: Number(args.crf || 20),
      inputProps: props,
      chromeMode: chromeModeVal,
      chromiumOptions,
      offthreadVideoThreads: 2,
      imageFormat: chosenImageFormat,
      cancelSignal,
      ...(chosenImageFormat === "jpeg" ? { jpegQuality } : {}),
      ...(effScale !== 1 ? { scale: effScale } : {}),
      ...(safeConcurrency ? { concurrency: safeConcurrency } : {}),
      onProgress: ({ renderedFrames, encodedFrames, progress }) => {
        if (renderedFrames > lastRendered) {
          lastRendered = renderedFrames;
          lastProgressMs = Date.now();
        }
        if (renderedFrames - lastLogged >= 50 || progress >= 1) {
          lastLogged = renderedFrames;
          process.stderr.write(
            `[render] comp=${composition.id} gl=${glMode} rendered=${renderedFrames} encoded=${encodedFrames} pct=${Math.round(progress * 100)}% elapsed_s=${((Date.now() - renderT0) / 1000).toFixed(1)}\n`,
          );
        }
      },
    };
    if (args["start-frame"] !== undefined && args["end-frame"] !== undefined) {
      opts.frameRange = [rangeStart, rangeEnd];
    }
    process.stderr.write(
      `[render] comp=${composition.id} gl=${glMode} chrome=${chromeModeVal} fmt=${chosenImageFormat} range=${opts.frameRange ? opts.frameRange.join("-") : `0-${composition.durationInFrames - 1}`} concurrency=${safeConcurrency ?? "auto"} scale=${effScale} timeout_s=${timeoutLimitS}\n`,
    );
    const watchdogTimer = setInterval(() => {
      if (watchdogError) return;
      const now = Date.now();
      const elapsedS = (now - renderT0) / 1000;
      const stallS = (now - lastProgressMs) / 1000;
      // 1. Stall detector: after 90s warm-up grace, abort only if zero frame progress for >= 120s.
      if (elapsedS >= 90 && stallS >= 120 && lastRendered < totalChunkFrames) {
        watchdogError = new Error(
          `[watchdog] Stalled at rendered=${lastRendered}/${totalChunkFrames} for ${stallS.toFixed(0)}s (gl=${glMode}) — aborting stalled worker.`,
        );
        watchdogError._watchdogAbort = true;
        process.stderr.write(`${watchdogError.message}\n`);
        try {
          cancel();
        } catch {
          // ignore cancel error
        }
        return;
      }
    }, 5000);
    try {
      await renderMedia(opts);
    } catch (err) {
      if (watchdogError) throw watchdogError;
      throw err;
    } finally {
      clearInterval(watchdogTimer);
    }
    if (watchdogError) throw watchdogError;
    return chosenImageFormat;
  }

  let gpuFallback = false;
  let usedGl = requestedGl;
  let usedChromeMode = requestedChromeMode;
  let usedImageFormat = requestedGl === "angle-egl" ? "png" : "jpeg";
  try {
    usedImageFormat = await doRender(requestedGl, requestedChromeMode);
  } catch (err) {
    if (requestedGl === "angle-egl" && !err?._watchdogAbort) {
      process.stderr.write(
        `[render] GPU angle-egl failed, falling back to swangle: ${err?.message || err}\n`,
      );
      gpuFallback = true;
      usedGl = "swangle";
      usedChromeMode = "headless-shell";
      usedImageFormat = await doRender(usedGl, usedChromeMode);
    } else {
      throw err;
    }
  }
  return {
    ok: true,
    out_mp4: outMp4,
    gl: usedGl,
    chrome_mode: usedChromeMode,
    image_format: usedImageFormat,
    gpu_fallback: gpuFallback,
    duration_ms: Date.now() - t0,
  };
}

async function runPlaywright(args) {
  const t0 = Date.now();
  const { chromium } = await import("playwright-core");
  const outMp4 = args["out-mp4"];
  const width = Math.max(120, Number(args.width || 480));
  const height = Math.max(120, Number(args.height || 854));
  const fps = Math.max(1, Number(args.fps || 30));
  const durationS = Math.max(0.2, Number(args["duration-s"] || 2.0));
  const totalFrames = Math.max(1, Math.round(durationS * fps));
  const targetUrl = args["html-file"] ? `file://${path.resolve(args["html-file"])}` : args.url;
  if (!targetUrl) {
    throw new Error("playwright command requires --html-file or --url");
  }
  const executablePath = findRemotionChrome();
  const tmpFrames = fs.mkdtempSync(path.join(os.tmpdir(), "oneall_pw_"));
  const pwAngle = args.gl === "angle-egl" ? "gl-egl" : "swiftshader";
  let browser;
  try {
    browser = await chromium.launch({
      executablePath,
      headless: true,
      args: [
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
        "--use-gl=angle",
        `--use-angle=${pwAngle}`,
      ],
    });
    const page = await browser.newPage({ viewport: { width, height } });
    await page.goto(targetUrl, { waitUntil: "networkidle", timeout: 30000 });
    for (let f = 0; f < totalFrames; f += 1) {
      const t = f / fps;
      await page.evaluate(
        ({ curT, curF, curFps }) => {
          if (typeof window.__ONEALL_SEEK__ === "function") {
            return window.__ONEALL_SEEK__(curT, curF, curFps);
          }
          return null;
        },
        { curT: t, curF: f, curFps: fps },
      );
      const framePath = path.join(tmpFrames, `frame_${String(f).padStart(5, "0")}.png`);
      await page.screenshot({ path: framePath, type: "png" });
    }
    fs.mkdirSync(path.dirname(outMp4), { recursive: true });
    execFileSync(
      "ffmpeg",
      [
        "-y",
        "-framerate",
        String(fps),
        "-i",
        path.join(tmpFrames, "frame_%05d.png"),
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        "20",
        "-movflags",
        "+faststart",
        outMp4,
      ],
      { stdio: "pipe" },
    );
    return {
      ok: true,
      out_mp4: outMp4,
      frames: totalFrames,
      executable_path: executablePath,
      duration_ms: Date.now() - t0,
    };
  } finally {
    if (browser) await browser.close();
    fs.rmSync(tmpFrames, { recursive: true, force: true });
  }
}

async function runCaptureWebpage(args) {
  const t0 = Date.now();
  const { chromium } = await import("playwright-core");
  const targetUrl = String(args.url || "").trim();
  const outPng = String(args["out-png"] || "").trim();
  if (!targetUrl || !outPng) {
    throw new Error("capture-webpage requires --url and --out-png");
  }
  const viewportMode = String(args.viewport || "desktop").toLowerCase();
  const defaultW = viewportMode === "mobile" ? 430 : 1280;
  const defaultH = viewportMode === "mobile" ? 932 : 1600;
  const width = Math.max(320, Math.min(2560, Number(args.width || defaultW)));
  const height = Math.max(400, Math.min(4000, Number(args.height || defaultH)));
  const dpr = Math.max(1, Math.min(2, Number(args.dpr || 2)));
  const fullPage = String(args["full-page"] || "false").toLowerCase() === "true";
  const focusText = String(args["focus-text"] || "").trim();
  const hideOverlays = String(args["hide-overlays"] ?? "true").toLowerCase() !== "false";
  let focusTexts = [];
  if (args["focus-texts"]) {
    try {
      const parsed = JSON.parse(String(args["focus-texts"]));
      if (Array.isArray(parsed)) {
        focusTexts = parsed.map((s) => String(s || "").trim()).filter(Boolean).slice(0, 6);
      }
    } catch {
      // ignore malformed JSON
    }
  }
  if (focusText && !focusTexts.includes(focusText)) {
    focusTexts.unshift(focusText);
  }
  focusTexts = focusTexts.slice(0, 6);
  const executablePath = findRemotionChrome();

  let browser;
  try {
    browser = await chromium.launch({
      executablePath,
      headless: true,
      args: [
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
      ],
    });
    const context = await browser.newContext({
      viewport: { width, height },
      deviceScaleFactor: dpr,
      userAgent:
        viewportMode === "mobile"
          ? "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
          : "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    });
    const page = await context.newPage();
    // SSRF guard on redirects/subresources: block non-http(s) and local/private/link-local hosts.
    await page.route("**/*", (route) => {
      const reqUrl = route.request().url();
      if (reqUrl.startsWith("data:") || reqUrl.startsWith("blob:") || reqUrl === "about:blank") {
        return route.continue();
      }
      try {
        const u = new URL(reqUrl);
        if (u.protocol !== "http:" && u.protocol !== "https:") {
          return route.abort("blockedbyclient");
        }
        const host = u.hostname.toLowerCase().replace(/^\[|\]$/g, "");
        if (
          host === "localhost" ||
          host === "::1" ||
          host === "0.0.0.0" ||
          host === "metadata.google.internal" ||
          host.endsWith(".local") ||
          host.endsWith(".internal") ||
          host.endsWith(".localhost") ||
          /^127\./.test(host) ||
          /^10\./.test(host) ||
          /^169\.254\./.test(host) ||
          /^192\.168\./.test(host) ||
          /^172\.(1[6-9]|2\d|3[01])\./.test(host) ||
          /^(fc|fd|fe80:)/i.test(host)
        ) {
          return route.abort("blockedbyclient");
        }
      } catch {
        return route.abort("blockedbyclient");
      }
      return route.continue();
    });
    const resp = await page.goto(targetUrl, { waitUntil: "domcontentloaded", timeout: 25000 });
    try {
      await page.waitForLoadState("networkidle", { timeout: 6000 });
    } catch {
      // Proceed even if background analytics stay open
    }
    await page.waitForTimeout(500);

    const status = resp ? resp.status() : 0;
    const finalUrl = page.url();
    const pageTitle = await page.title().catch(() => "");

    // Detect bot/CAPTCHA/paywall gates honestly — NEVER attempt to bypass them.
    const gateCheck = await page.evaluate(() => {
      const txt = (document.body?.innerText || "").slice(0, 3000).toLowerCase();
      const title = (document.title || "").toLowerCase();
      const hasCaptcha =
        Boolean(document.querySelector('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], .cf-turnstile, #challenge-running')) ||
        /verify you are human|just a moment|enable javascript and cookies|captcha/i.test(title + " " + txt);
      const hasLoginGate =
        Boolean(document.querySelector('input[type="password"]')) &&
        txt.length < 900 &&
        /sign in|log in|subscribe to read/i.test(txt);
      return { hasCaptcha, hasLoginGate, textLen: txt.length };
    });

    if (gateCheck.hasCaptcha) {
      return {
        ok: false,
        blocked: true,
        block_reason: "anti_bot_or_captcha",
        http_status: status,
        final_url: finalUrl,
        title: pageTitle,
        duration_ms: Date.now() - t0,
      };
    }

    // Politely hide non-essential sticky cookie/fundraising banners (never bypasses paywalls/logins/CAPTCHAs).
    if (hideOverlays) {
      try {
        await page.addStyleTag({
          content: `
            #centralNotice, .cn-fundraising, .frb-inline, .frb-nag,
            [id*="cookie-banner"], [class*="cookie-banner"], [id*="cookie-consent"],
            [class*="cookie-consent"], [id*="onetrust-banner"], [class*="onetrust-banner"],
            [id*="sp_message_container"], .fc-consent-root {
              display: none !important;
              visibility: hidden !important;
            }
          `,
        });
        await page.waitForTimeout(120);
      } catch {
        // ignore CSP-restricted style injection
      }
    }

    let focusBbox = null;
    const focusBboxes = {};
    let focusMatched = false;
    let scrollY = 0;
    if (focusTexts.length > 0) {
      const targetMeta = await page.evaluate((needles) => {
        const norm = (s) => String(s || "").replace(/\s+/g, " ").trim().toLowerCase();
        const cleanNeedles = needles.map((n) => ({ raw: n, norm: norm(n) })).filter((n) => n.norm);
        if (!cleanNeedles.length) return null;
        for (const d of document.querySelectorAll("details:not([open])")) {
          const dt = norm(d.textContent);
          if (cleanNeedles.some((n) => dt.includes(n.norm))) d.setAttribute("open", "");
        }
        const selectors = "h1,h2,h3,h4,p,blockquote,li,figcaption,td,th,span,div";
        const nodes = Array.from(document.querySelectorAll(selectors));
        let firstEl = null;
        let matchedCount = 0;
        for (let idx = 0; idx < cleanNeedles.length; idx += 1) {
          const target = cleanNeedles[idx].norm;
          let best = null;
          for (const el of nodes) {
            const st = window.getComputedStyle(el);
            if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) continue;
            const text = norm(el.innerText || el.textContent || "");
            if (!text || !text.includes(target)) continue;
            const r = el.getBoundingClientRect();
            if (r.width < 12 || r.height < 8) continue;
            const area = r.width * r.height;
            if (!best || text.length < best.len || (text.length === best.len && area < best.area)) {
              best = { el, len: text.length, area };
            }
          }
          if (best) {
            best.el.setAttribute(`data-oneall-focus-${idx}`, cleanNeedles[idx].raw);
            if (!firstEl) firstEl = best.el;
            matchedCount += 1;
          }
        }
        if (!firstEl) return null;
        const pre = firstEl.getBoundingClientRect();
        const absTop = pre.top + (window.scrollY || document.documentElement.scrollTop || 0);
        const scrollTarget = Math.max(0, Math.round(absTop - window.innerHeight * 0.36));
        window.scrollTo({ top: scrollTarget, left: 0, behavior: "instant" });
        document.documentElement.scrollTop = scrollTarget;
        document.body.scrollTop = scrollTarget;
        return { scrollTarget, matchedCount, count: cleanNeedles.length };
      }, focusTexts);

      if (targetMeta) {
        await page.waitForTimeout(250);
        const foundList = await page.evaluate((count) => {
          const sy = window.scrollY || document.documentElement.scrollTop || 0;
          const out = [];
          for (let idx = 0; idx < count; idx += 1) {
            const attr = `data-oneall-focus-${idx}`;
            const el = document.querySelector(`[${attr}]`);
            if (!el) continue;
            const rawKey = el.getAttribute(attr) || "";
            el.removeAttribute(attr);
            const rect = el.getBoundingClientRect();
            out.push({
              key: rawKey,
              x: rect.left,
              y: rect.top,
              w: rect.width,
              h: rect.height,
              docY: rect.top + sy,
              scrollY: sy,
            });
          }
          return out;
        }, targetMeta.count);
        for (const found of foundList || []) {
          if (!found || found.w < 8 || found.h < 6) continue;
          scrollY = Math.max(scrollY, Number(found.scrollY || 0));
          const rawY = fullPage ? found.docY : found.y;
          const inViewport = fullPage || (rawY + found.h > 0 && rawY < height);
          if (!inViewport) continue;
          const bx = Math.max(0, Math.round(found.x * dpr));
          const by = Math.max(0, Math.round(rawY * dpr));
          const bw = Math.max(1, Math.round(found.w * dpr));
          const bh = Math.max(1, Math.round(found.h * dpr));
          const box = [bx, by, bw, bh];
          focusBboxes[found.key] = box;
          if (!focusBbox) {
            focusBbox = box;
            focusMatched = true;
          }
        }
      }
    }

    fs.mkdirSync(path.dirname(outPng), { recursive: true });
    await page.screenshot({ path: outPng, type: "png", fullPage });
    return {
      ok: true,
      out_png: outPng,
      http_status: status,
      final_url: finalUrl,
      title: pageTitle,
      viewport: { width, height, dpr, mode: viewportMode, full_page: fullPage },
      focus_text: focusTexts[0] || null,
      focus_texts: focusTexts,
      focus_matched: focusMatched,
      focus_bbox: focusBbox,
      focus_bboxes: focusBboxes,
      hide_overlays: hideOverlays,
      scroll_y: scrollY,
      possible_paywall: Boolean(gateCheck.hasLoginGate),
      duration_ms: Date.now() - t0,
    };
  } finally {
    if (browser) await browser.close();
  }
}

function runCheckDeps() {
  const req = createRequire(import.meta.url);
  const packages = {};
  for (const pkg of PRO_JS_PACKAGES) {
    try {
      req.resolve(pkg);
      packages[pkg] = true;
    } catch {
      try {
        packages[pkg] = Boolean(import.meta.resolve(pkg));
      } catch {
        packages[pkg] = false;
      }
    }
  }
  const chrome = findRemotionChrome();
  const ok = Object.values(packages).every(Boolean) && Boolean(chrome);
  return { ok, packages, chrome };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const cmd = args._[0];
  let result;
  if (cmd === "preflight") result = runPreflight(args);
  else if (cmd === "bundle-project") result = await bundleProject(args["scenes-dir"] || null, args["public-dir"] || null, args["extra-entry"] || null, args["out-dir"] || null);
  else if (cmd === "bundle") result = await runBundle(args);
  else if (cmd === "stills") result = await runStills(args);
  else if (cmd === "render") result = await runRender(args);
  else if (cmd === "playwright") result = await runPlaywright(args);
  else if (cmd === "capture-webpage") result = await runCaptureWebpage(args);
  else if (cmd === "check-deps") result = runCheckDeps();
  else throw new Error(`Unknown command: ${cmd}`);
  process.stdout.write(`${JSON.stringify(result)}\n`);
}

main().catch((err) => {
  process.stderr.write(`${err.stack || err.message || err}\n`);
  process.exit(1);
});
