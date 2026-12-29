import { getOAuthApi, OAuthProvider, type OAuthProviderOptions } from "@cloudflare/workers-oauth-provider";
import { extractBearerToken, handleAuthorize, timingSafeEqualToken } from "./auth";
import { handleMcpRequest } from "./mcp_server";
import { handleInternalR2Routes, handleR2Routes } from "./r2_routes";
import type { Env, StudioAuthProps } from "./types";

const MCP_CANONICAL_RESOURCE = "https://oneall-studio-mcp.chibaole123a.workers.dev/mcp";

const oauthMcpHandler: { fetch: ExportedHandlerFetchHandler<Env> } = {
  async fetch(request, env, ctx) {
    const props = (ctx as ExecutionContext & { props?: Partial<StudioAuthProps> }).props;
    const authCtx: StudioAuthProps = {
      userId: props?.userId ?? "owner",
      role: "owner",
      authMethod: "oauth",
    };
    return handleMcpRequest(request, env, ctx, authCtx);
  },
};

const oauthOptions: OAuthProviderOptions<Env> = {
  apiHandlers: { "/mcp": oauthMcpHandler },
  authorizeEndpoint: "/authorize",
  tokenEndpoint: "/token",
  clientRegistrationEndpoint: "/register",
  clientIdMetadataDocumentEnabled: true,
  refreshTokenTTL: 2592000,
  refreshTokenIdleTTL: 2592000,
  scopesSupported: ["studio:all", "offline_access"],
  resourceMetadata: {
    resource: MCP_CANONICAL_RESOURCE,
  },
  defaultHandler: {
    async fetch(request, env) {
      const url = new URL(request.url);
      if (url.pathname === "/authorize") {
        return handleAuthorize(request, env, getOAuthApi(oauthOptions, env));
      }
      return Response.json({ ok: false, error: "Not Found" }, { status: 404 });
    },
  },
};

const oauthProvider = new OAuthProvider<Env>(oauthOptions);

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);

    if (url.pathname === "/health" && request.method === "GET") {
      return Response.json({
        ok: true,
        service: "oneall-studio-mcp",
        version: "4.0.0",
        studio_version: "17.0",
        compute_backend: "github_actions",
        mcp_endpoint: "/mcp",
      });
    }

    if (
      url.pathname === "/internal/r2-list" ||
      url.pathname.startsWith("/internal/r2/") ||
      url.pathname.startsWith("/internal/r2-mp/")
    ) {
      const internalRes = await handleInternalR2Routes(request, env);
      if (internalRes) return internalRes;
    }

    if (
      url.pathname.startsWith("/media/") ||
      url.pathname.startsWith("/upload/") ||
      url.pathname === "/studio/upload"
    ) {
      const r2Res = await handleR2Routes(request, env);
      if (r2Res) return r2Res;
    }

    if (url.pathname === "/mcp") {
      const token = extractBearerToken(request);
      if (token && await timingSafeEqualToken(token, env.STUDIO_BEARER_TOKEN)) {
        const bearerAuth: StudioAuthProps = {
          userId: "owner",
          role: "owner",
          authMethod: "bearer",
        };
        return handleMcpRequest(request, env, ctx, bearerAuth);
      }
    }

    return oauthProvider.fetch(request, env, ctx);
  },
} satisfies ExportedHandler<Env>;
