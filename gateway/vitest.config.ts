import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [
    cloudflareTest({
      config: true,
      miniflare: {
        bindings: {
          MODAL_DISPATCH_URL: "https://mock-modal.local",
          COMPUTE_BACKEND: "modal",
          GITHUB_REPO: "chibaole123a-ops/oneall-studio-mcp",
          GITHUB_WORKFLOW_FILE: "studio-job.yml",
          GH_TOKEN: "test-gh-token-only-for-vitest",
          // SHA-256("test-owner-passphrase")
          STUDIO_OWNER_PASSPHRASE_HASH: "460f5b55757d28857d3464b7df300e7e467c462e84a9e6f30e64e6f56b4f8c09",
          STUDIO_BEARER_TOKEN: "test-bearer-token-only-for-vitest",
          STUDIO_INTERNAL_SECRET: "test-internal-secret-only-for-vitest",
          MEDIA_SIGNING_SECRET: "test-media-signing-secret-only-for-vitest",
        },
      },
    }),
  ],
});
