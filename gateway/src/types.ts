export interface Env {
  OAUTH_KV: KVNamespace;
  STUDIO_KV: KVNamespace;
  MEDIA_BUCKET: R2Bucket;
  GITHUB_REPO?: string;
  GITHUB_WORKFLOW_FILE?: string;
  GH_TOKEN?: string;
  STUDIO_OWNER_PASSPHRASE_HASH: string;
  STUDIO_BEARER_TOKEN: string;
  STUDIO_INTERNAL_SECRET: string;
  MEDIA_SIGNING_SECRET: string;
  OAUTH_PROVIDER?: unknown;
}

export interface StudioAuthProps extends Record<string, unknown> {
  userId: string;
  role: "owner";
  authMethod: "bearer" | "oauth";
}

export interface ModalMediaRef {
  r2_key?: string;
  inline_base64?: string;
  mime_type?: string;
  label?: string;
}

export interface ModalToolResponse {
  ok: boolean;
  summary: string;
  data?: Record<string, unknown>;
  next_step_hint?: string;
  estimated_cost_usd?: number;
  job_id?: string;
  status?: "done" | "queued" | "running" | "failed";
  media?: ModalMediaRef[];
  error_code?: string;
}
