import { bindings, defineConfig } from "cf/config";
import * as entrypoint from "./src/index.ts" with { type: "cf-worker" };

export default defineConfig({
  worker: {
    name: "oneall-studio-mcp",
    entrypoint,
    compatibilityDate: "2026-12-20",
    compatibilityFlags: ["nodejs_compat", "global_fetch_strictly_public"],
    workersDev: true,
    observability: {
      enabled: true,
      logs: { enabled: true, headSamplingRate: 1 },
      traces: { enabled: true, headSamplingRate: 0.1 },
      issues: { enabled: true },
    },
    env: {
      OAUTH_KV: bindings.kv({ id: "345144f0560d4bb0a7e3efb1b3cdee7a" }),
      STUDIO_KV: bindings.kv({ id: "e1bd485077e641d2a58a18f7daba11c5" }),
      MEDIA_BUCKET: bindings.r2({ name: "oneall-studio-media" }),
      GITHUB_REPO: bindings.text("chibaole123a-ops/oneall-studio-mcp"),
      GITHUB_WORKFLOW_FILE: bindings.text("studio-job.yml"),
      GH_TOKEN: bindings.secret(),
      STUDIO_OWNER_PASSPHRASE_HASH: bindings.secret(),
      STUDIO_BEARER_TOKEN: bindings.secret(),
      STUDIO_INTERNAL_SECRET: bindings.secret(),
      MEDIA_SIGNING_SECRET: bindings.secret(),
    },
  },
});
