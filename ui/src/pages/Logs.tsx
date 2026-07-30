import { Fragment, useState } from "react";
import { api, type KeyRow, type LogRow } from "../api";
import {
  Badge, Card, EmptyState, ErrorBox, Select, Skeleton, Td, Th,
} from "../components/ui";
import { usePoll } from "../hooks";

const OK_STATUSES = new Set(["ok", "cache_hit"]);

export function Logs() {
  const [keyFilter, setKeyFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [limit, setLimit] = useState(50);
  const [auto, setAuto] = useState(true);
  const [expanded, setExpanded] = useState<string | null>(null);

  const { data, error, loading, refresh } = usePoll(async () => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (keyFilter) qs.set("key", keyFilter);
    const [logs, keys] = await Promise.all([
      api<{ logs: LogRow[] }>(`/admin/logs?${qs}`),
      api<{ keys: KeyRow[] }>("/admin/keys"),
    ]);
    return { logs: logs.logs, keys: keys.keys };
  }, auto ? 5000 : null, [keyFilter, limit]);

  if (error) return <ErrorBox message={error} onRetry={() => void refresh()} />;

  const rows = (data?.logs ?? []).filter(
    (l) => !statusFilter || l.status === statusFilter,
  );
  const statuses = [...new Set((data?.logs ?? []).map((l) => l.status))].sort();

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Request logs</h1>
        <div className="flex flex-wrap items-center gap-2">
          <Select value={keyFilter} onChange={(e) => setKeyFilter(e.target.value)}>
            <option value="">all keys</option>
            {(data?.keys ?? []).map((k) => (
              <option key={k.virtual_key} value={k.virtual_key}>{k.team}</option>
            ))}
          </Select>
          <Select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="">all statuses</option>
            {statuses.map((s) => <option key={s} value={s}>{s}</option>)}
          </Select>
          <Select value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
            {[25, 50, 100, 200].map((n) => <option key={n} value={n}>last {n}</option>)}
          </Select>
          <label className="flex items-center gap-1.5 text-sm text-slate-600 dark:text-slate-400">
            <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />
            auto-refresh
          </label>
        </div>
      </div>
      <Card className="overflow-x-auto p-0">
        {loading || !data ? (
          <Skeleton rows={8} />
        ) : rows.length === 0 ? (
          <EmptyState
            title="No requests yet"
            hint="Send one through the gateway — see the quickstart curl in the README."
          />
        ) : (
          <table className="w-full">
            <thead>
              <tr>
                <Th>Time</Th><Th>Key</Th><Th>Model</Th><Th>Provider</Th><Th>Status</Th>
                <Th>Cache</Th><Th>Cost</Th><Th>ms</Th>
              </tr>
            </thead>
            <tbody>
              {rows.map((l) => (
                <Fragment key={l.request_id}>
                  <tr
                    className="cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/40"
                    onClick={() => setExpanded(expanded === l.request_id ? null : l.request_id)}
                  >
                    <Td className="whitespace-nowrap font-mono text-xs">
                      {l.created_at.slice(0, 19).replace("T", " ")}
                    </Td>
                    <Td className="font-mono text-xs">{l.virtual_key.slice(9, 20)}…</Td>
                    <Td>{l.requested_model ?? "—"}</Td>
                    <Td>
                      {l.resolved_provider ?? "—"}
                      {l.fallback && <Badge color="violet">fallback</Badge>}
                    </Td>
                    <Td>
                      <Badge color={OK_STATUSES.has(l.status) ? "green" : "red"}>{l.status}</Badge>
                    </Td>
                    <Td>{l.cache ?? "—"}</Td>
                    <Td className="font-mono text-xs">${l.cost_usd.toFixed(8)}</Td>
                    <Td>{l.latency_ms ?? "—"}</Td>
                  </tr>
                  {expanded === l.request_id && (
                    <tr>
                      <Td className="bg-slate-50 dark:bg-slate-950/60" colSpan={8}>
                        <pre className="overflow-x-auto p-2 text-xs">
                          {JSON.stringify(l, null, 2)}
                        </pre>
                      </Td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
