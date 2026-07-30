export type KeyRow = {
  virtual_key: string; team: string; monthly_budget_usd: number; rpm_limit: number;
  model_allowlist: string[]; cache_enabled: boolean;
  cache_similarity_threshold: number | null; status: "active" | "disabled";
  created_at: string; month_requests: number; month_cost_usd: number;
};
export type LogRow = {
  request_id: string; virtual_key: string; requested_model: string | null;
  resolved_provider: string | null; resolved_model: string | null; status: string;
  prompt_tokens: number; completion_tokens: number; cost_usd: number;
  cache: string | null; fallback: boolean; route_reason: string | null;
  retries: number; latency_ms: number | null; upstream_ms: number | null; created_at: string;
};
export type DailyPoint = { day: string; requests: number; cost_usd: number; cache_hits: number };
export type CacheStats = {
  hits: number; misses: number; hit_rate: number;
  per_key: Record<string, { hits: number; misses: number }>;
};

export class UnauthorizedError extends Error {}

export const token = {
  get: () => localStorage.getItem("prism-admin-token") ?? "",
  set: (t: string) => localStorage.setItem("prism-admin-token", t),
  clear: () => localStorage.removeItem("prism-admin-token"),
};

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, {
    ...init,
    headers: {
      "X-Admin-Token": token.get(),
      // only for JSON bodies — FormData/Blob need the browser's own boundary header
      ...(typeof init?.body === "string" ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });
  if (r.status === 401) {
    token.clear();
    window.dispatchEvent(new Event("prism-unauthorized"));
    throw new UnauthorizedError("invalid admin token");
  }
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try {
      const body = await r.json();
      msg = body.detail ?? body.error?.message ?? msg;
    } catch { /* non-JSON error body */ }
    throw new Error(msg);
  }
  return r.json() as Promise<T>;
}

export function toast(message: string, kind: "error" | "success" = "error") {
  window.dispatchEvent(new CustomEvent("prism-toast", { detail: { message, kind } }));
}
