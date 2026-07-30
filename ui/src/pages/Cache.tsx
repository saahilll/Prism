import { api, type CacheStats } from "../api";
import { Card, EmptyState, ErrorBox, Skeleton, StatCard, Td, Th } from "../components/ui";
import { usePoll } from "../hooks";

export function Cache() {
  const { data, error, loading, refresh } = usePoll(
    () => api<CacheStats>("/admin/cache/stats"), 10000);

  if (error) return <ErrorBox message={error} onRetry={() => void refresh()} />;
  if (loading || !data) return <Skeleton rows={4} />;

  const perKey = Object.entries(data.per_key);
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Semantic cache</h1>
      <div className="grid grid-cols-3 gap-4">
        <StatCard label="Hits" value={data.hits.toLocaleString()} />
        <StatCard label="Misses" value={data.misses.toLocaleString()} />
        <StatCard label="Hit rate" value={`${(data.hit_rate * 100).toFixed(1)}%`} />
      </div>
      <Card className="p-0">
        {perKey.length === 0 ? (
          <EmptyState title="No cache activity yet" hint="Only cache-enabled keys appear here." />
        ) : (
          <table className="w-full">
            <thead>
              <tr><Th>Key</Th><Th>Hits</Th><Th>Misses</Th><Th>Hit rate</Th></tr>
            </thead>
            <tbody>
              {perKey.map(([key, s]) => (
                <tr key={key}>
                  <Td className="font-mono text-xs">{key}</Td>
                  <Td>{s.hits}</Td>
                  <Td>{s.misses}</Td>
                  <Td>{s.hits + s.misses > 0
                    ? `${((s.hits / (s.hits + s.misses)) * 100).toFixed(1)}%` : "—"}</Td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  );
}
