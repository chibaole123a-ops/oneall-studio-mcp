# OneAll Cloud Video Workstation MCP (v17.0) — Setup & Connect

## 1. Architecture
- **MCP Gateway & Storage (`$0`):** Cloudflare Worker (`oneall-studio-mcp`) + R2 (`oneall-studio-media`) + KV (`OAUTH_KV`, `STUDIO_KV`).
- **Compute & Parallel Matrix Render (`$0`):** GitHub Actions (`ubuntu-latest`, 6 warm caches kept alive by `.github/workflows/keep-cache-warm.yml`).

## 2. Connect Any MCP Client
- **Endpoint:** `https://oneall-studio-mcp.chibaole123a.workers.dev/mcp`
- **Auth Mode A (OAuth 2.1 + PKCE):** Point Claude Desktop, ChatGPT, Cursor, or any OAuth MCP client at the endpoint and approve with the owner passphrase.
- **Auth Mode B (Static Bearer Token):**
  ```json
  {
    "mcpServers": {
      "oneall-studio": {
        "url": "https://oneall-studio-mcp.chibaole123a.workers.dev/mcp",
        "headers": {
          "Authorization": "Bearer <STUDIO_BEARER_TOKEN>"
        }
      }
    }
  }
  ```

## 3. Local Verification & Deploy Workflow
1. Run all local checks (`$0`):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts/check.ps1
   ```
2. Sync `studio_seed/` (single skill, LUTs, SFX, NASA Earth textures, `providers.json`) to Cloudflare R2:
   ```powershell
   .\.venv\Scripts\python.exe scripts\sync_brain_r2.py
   ```
3. Deploy Cloudflare Worker:
   ```powershell
   npm --prefix gateway run deploy
   ```
4. Sync GitHub Actions secrets (only when secrets change) & push to `main`:
   ```powershell
   .\.venv\Scripts\python.exe scripts\sync_github_secrets.py
   git push origin main
   ```
