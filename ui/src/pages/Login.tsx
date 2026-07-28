import { useState, type FormEvent } from "react";
import { api, token } from "../api";
import { Button, Card, Input } from "../components/ui";

export function Login({ onLogin }: { onLogin: () => void }) {
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    token.set(value.trim());
    try {
      await api("/admin/usage");
      onLogin();
    } catch (err) {
      token.clear();
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 dark:bg-slate-950">
      <Card className="w-full max-w-sm">
        <div className="mb-4 flex items-center gap-2">
          <span className="text-xl text-violet-500">▲</span>
          <span className="text-xl font-bold text-slate-900 dark:text-slate-50">Prism Console</span>
        </div>
        <form onSubmit={submit} className="space-y-3">
          <Input
            type="password"
            placeholder="Admin token"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            autoFocus
          />
          {error && <div className="text-sm text-red-600 dark:text-red-400">{error}</div>}
          <Button type="submit" disabled={busy || !value.trim()} className="w-full">
            {busy ? "Connecting…" : "Connect"}
          </Button>
        </form>
        <p className="mt-3 text-xs text-slate-500">
          The token from <code>PRISM_ADMIN_TOKEN</code> (default <code>prism-admin-demo</code>).
        </p>
      </Card>
    </div>
  );
}
