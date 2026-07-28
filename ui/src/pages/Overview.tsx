import {
  Bar, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { api, type CacheStats, type DailyPoint, type KeyRow } from "../api";
import { Card, ErrorBox, Skeleton, StatCard } from "../components/ui";
import { usePoll } from "../hooks";

function fillDays(n: number, points: DailyPoint[]): DailyPoint[] {
  const byDay = new Map(points.map((p) => [p.day, p]));
  const out: DailyPoint[] = [];
  const d = new Date();
  d.setDate(d.getDate() - (n - 1));
  for (let i = 0; i < n; i++) {
    const day = d.toISOString().slice(0, 10);
    out.push(byDay.get(day) ?? { day, requests: 0, cost_usd: 0, cache_hits: 0 });
    d.setDate(d.getDate() + 1);
  }
  return out;
}

export function Overview() {
  const { data, error, loading, refresh } = usePoll(async () => {
    const [daily, keys, cache] = await Promise.all([
      api<{ days: DailyPoint[] }>("/admin/usage/daily?days=30"),
      api<{ keys: KeyRow[] }>("/admin/keys"),
      api<CacheStats>("/admin/cache/stats"),
    ]);
    return { daily: fillDays(30, daily.days), keys: keys.keys, cache };
  }, 5000);

  if (error) return <ErrorBox message={error} onRetry={refresh} />;
  if (loading || !data) return <Skeleton rows={6} />;

  const requests = data.keys.reduce((s, k) => s + k.month_requests, 0);
  const cost = data.keys.reduce((s, k) => s + k.month_cost_usd, 0);
  const active = data.keys.filter((k) => k.status === "active").length;

  return (
    <div className="space-y-6">
      <h1 className="text-xl font-semibold">Overview</h1>
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <StatCard label="Requests this month" value={requests.toLocaleString()} />
        <StatCard label="Cost this month" value={`$${cost.toFixed(4)}`} />
        <StatCard
          label="Cache hit rate"
          value={`${(data.cache.hit_rate * 100).toFixed(1)}%`}
          sub={`${data.cache.hits} hits / ${data.cache.misses} misses`}
        />
        <StatCard label="Active keys" value={String(active)} sub={`${data.keys.length} total`} />
      </div>
      <Card>
        <div className="mb-3 text-sm font-medium text-slate-600 dark:text-slate-400">
          Last 30 days — requests and cost
        </div>
        <div className="h-64">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={data.daily}>
              <XAxis dataKey="day" tick={{ fontSize: 10 }} tickFormatter={(d: string) => d.slice(5)} />
              <YAxis yAxisId="req" tick={{ fontSize: 10 }} allowDecimals={false} />
              <YAxis yAxisId="usd" orientation="right" tick={{ fontSize: 10 }} />
              <Tooltip
                formatter={(value, name, _item, _index, _payload): any => {
                  if (value === undefined || name === undefined) return [value, name];
                  return name === "cost_usd" ? [`$${(value as number).toFixed(6)}`, "cost"] : [value, name];
                }}
              />
              <Bar yAxisId="req" dataKey="requests" fill="#8b5cf6" radius={[3, 3, 0, 0]} />
              <Line yAxisId="usd" dataKey="cost_usd" stroke="#10b981" dot={false} strokeWidth={2} />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </Card>
    </div>
  );
}
