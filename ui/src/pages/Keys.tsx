import { useState, type FormEvent } from "react";
import { api, toast, type KeyRow } from "../api";
import {
  Badge, Button, Card, EmptyState, ErrorBox, Field, Input, Modal, Skeleton,
  SlideOver, Td, Th,
} from "../components/ui";
import { usePoll } from "../hooks";

function maskKey(k: string) {
  return `${k.slice(0, 9)}…${k.slice(-4)}`;
}

function copy(text: string) {
  void navigator.clipboard.writeText(text);
  toast("Copied to clipboard", "success");
}

function BudgetBar({ used, limit }: { used: number; limit: number }) {
  const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 0;
  return (
    <div>
      <div className="h-1.5 w-28 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
        <div
          className={`h-full ${pct >= 90 ? "bg-red-500" : "bg-violet-500"}`}
          style={{ width: `${pct}%` }}
        />
      </div>
      <div className="mt-1 text-xs text-slate-500">
        ${used.toFixed(4)} / ${limit}
      </div>
    </div>
  );
}

type FormState = {
  team: string; monthly_budget_usd: string; rpm_limit: string;
  model_allowlist: string[]; cache_enabled: boolean; cache_similarity_threshold: string;
};

function KeyForm({ initial, models, onClose, onSaved }: {
  initial: KeyRow | null;
  models: string[];
  onClose: () => void;
  onSaved: (createdKey: string | null) => void;
}) {
  const [form, setForm] = useState<FormState>({
    team: initial?.team ?? "",
    monthly_budget_usd: String(initial?.monthly_budget_usd ?? 10),
    rpm_limit: String(initial?.rpm_limit ?? 60),
    model_allowlist: initial?.model_allowlist ?? ["fast"],
    cache_enabled: initial?.cache_enabled ?? false,
    cache_similarity_threshold: String(initial?.cache_similarity_threshold ?? 0.9),
  });
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    const payload = {
      monthly_budget_usd: Number(form.monthly_budget_usd),
      rpm_limit: Number(form.rpm_limit),
      model_allowlist: form.model_allowlist,
      cache_enabled: form.cache_enabled,
      cache_similarity_threshold: form.cache_enabled
        ? Number(form.cache_similarity_threshold)
        : null,
    };
    try {
      if (initial) {
        await api<KeyRow>(`/admin/keys/${initial.virtual_key}`, {
          method: "PATCH", body: JSON.stringify(payload),
        });
        toast("Key updated", "success");
        onSaved(null);
      } else {
        const row = await api<KeyRow>("/admin/keys", {
          method: "POST", body: JSON.stringify({ team: form.team, ...payload }),
        });
        onSaved(row.virtual_key);
      }
    } catch (err) {
      toast(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <SlideOver title={initial ? `Edit ${initial.team}` : "Create key"} onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        {!initial && (
          <Field label="Team (a–z, 0–9, dashes)">
            <Input
              value={form.team}
              onChange={(e) => setForm({ ...form, team: e.target.value })}
              placeholder="acme"
              required
            />
          </Field>
        )}
        <Field label="Monthly budget (USD)">
          <Input
            type="number" min="0" step="any" value={form.monthly_budget_usd}
            onChange={(e) => setForm({ ...form, monthly_budget_usd: e.target.value })}
          />
        </Field>
        <Field label="Requests per minute">
          <Input
            type="number" min="1" value={form.rpm_limit}
            onChange={(e) => setForm({ ...form, rpm_limit: e.target.value })}
          />
        </Field>
        <Field label="Model allowlist">
          <div className="flex flex-wrap gap-3">
            {models.map((m) => (
              <label key={m} className="flex items-center gap-1.5 text-sm">
                <input
                  type="checkbox"
                  checked={form.model_allowlist.includes(m)}
                  onChange={(e) =>
                    setForm({
                      ...form,
                      model_allowlist: e.target.checked
                        ? [...form.model_allowlist, m]
                        : form.model_allowlist.filter((x) => x !== m),
                    })
                  }
                />
                {m}
              </label>
            ))}
          </div>
        </Field>
        <Field label="Semantic cache">
          <label className="flex items-center gap-1.5 text-sm">
            <input
              type="checkbox"
              checked={form.cache_enabled}
              onChange={(e) => setForm({ ...form, cache_enabled: e.target.checked })}
            />
            enabled
          </label>
        </Field>
        {form.cache_enabled && (
          <Field label="Similarity threshold (0–1]">
            <Input
              type="number" min="0.01" max="1" step="0.01"
              value={form.cache_similarity_threshold}
              onChange={(e) => setForm({ ...form, cache_similarity_threshold: e.target.value })}
            />
          </Field>
        )}
        <div className="flex gap-2 pt-2">
          <Button type="submit" disabled={busy || form.model_allowlist.length === 0}>
            {busy ? "Saving…" : initial ? "Save changes" : "Create key"}
          </Button>
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
        </div>
      </form>
    </SlideOver>
  );
}

export function Keys() {
  const [editing, setEditing] = useState<KeyRow | null>(null);
  const [creating, setCreating] = useState(false);
  const [createdKey, setCreatedKey] = useState<string | null>(null);

  const { data, error, loading, refresh } = usePoll(async () => {
    const [keys, models] = await Promise.all([
      api<{ keys: KeyRow[] }>("/admin/keys"),
      api<{ models: string[] }>("/admin/models"),
    ]);
    return { keys: keys.keys, models: models.models };
  }, 15000);

  async function toggleStatus(k: KeyRow) {
    const next = k.status === "active" ? "disabled" : "active";
    if (next === "disabled" && !confirm(`Disable ${k.team}'s key? Requests will get 401.`)) return;
    try {
      await api(`/admin/keys/${k.virtual_key}`, {
        method: "PATCH", body: JSON.stringify({ status: next }),
      });
      toast(`Key ${next}`, "success");
      void refresh();
    } catch (err) {
      toast(err instanceof Error ? err.message : String(err));
    }
  }

  if (error) return <ErrorBox message={error} onRetry={() => void refresh()} />;

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold">Virtual keys</h1>
        <Button onClick={() => setCreating(true)}>+ Create key</Button>
      </div>
      <Card className="overflow-x-auto p-0">
        {loading || !data ? (
          <Skeleton rows={5} />
        ) : data.keys.length === 0 ? (
          <EmptyState title="No keys yet" hint="Create one to get started." />
        ) : (
          <table className="w-full">
            <thead>
              <tr>
                <Th>Team</Th><Th>Key</Th><Th>Status</Th><Th>Budget</Th>
                <Th>RPM</Th><Th>Models</Th><Th>Cache</Th><Th></Th>
              </tr>
            </thead>
            <tbody>
              {data.keys.map((k) => (
                <tr key={k.virtual_key} className="hover:bg-slate-50 dark:hover:bg-slate-800/40">
                  <Td className="font-medium">{k.team}</Td>
                  <Td>
                    <span className="font-mono text-xs">{maskKey(k.virtual_key)}</span>{" "}
                    <button
                      onClick={() => copy(k.virtual_key)}
                      className="text-xs text-violet-500 hover:underline"
                    >
                      copy
                    </button>
                  </Td>
                  <Td>
                    <Badge color={k.status === "active" ? "green" : "gray"}>{k.status}</Badge>
                  </Td>
                  <Td><BudgetBar used={k.month_cost_usd} limit={k.monthly_budget_usd} /></Td>
                  <Td>{k.rpm_limit}</Td>
                  <Td>
                    <div className="flex flex-wrap gap-1">
                      {k.model_allowlist.map((m) => (
                        <Badge key={m} color="violet">{m}</Badge>
                      ))}
                    </div>
                  </Td>
                  <Td>
                    {k.cache_enabled
                      ? <Badge color="green">on · {k.cache_similarity_threshold}</Badge>
                      : <Badge color="gray">off</Badge>}
                  </Td>
                  <Td>
                    <div className="flex gap-2 text-xs">
                      <button className="text-violet-500 hover:underline" onClick={() => setEditing(k)}>
                        edit
                      </button>
                      <button className="text-slate-500 hover:underline" onClick={() => void toggleStatus(k)}>
                        {k.status === "active" ? "disable" : "enable"}
                      </button>
                    </div>
                  </Td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      {(creating || editing) && data && (
        <KeyForm
          initial={editing}
          models={data.models}
          onClose={() => { setCreating(false); setEditing(null); }}
          onSaved={(newKey) => {
            setCreating(false);
            setEditing(null);
            setCreatedKey(newKey);
            void refresh();
          }}
        />
      )}

      {createdKey && (
        <Modal title="Key created" onClose={() => setCreatedKey(null)}>
          <p className="mb-2 text-sm text-slate-600 dark:text-slate-400">
            Store this key now — it's shown in full here and masked everywhere else.
          </p>
          <div className="flex items-center gap-2 rounded-lg bg-slate-100 p-3 font-mono text-sm dark:bg-slate-950">
            <span className="break-all">{createdKey}</span>
          </div>
          <div className="mt-4 flex gap-2">
            <Button onClick={() => copy(createdKey)}>Copy</Button>
            <Button variant="ghost" onClick={() => setCreatedKey(null)}>Done</Button>
          </div>
        </Modal>
      )}
    </div>
  );
}
