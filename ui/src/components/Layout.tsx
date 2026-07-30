import { type ReactNode } from "react";
import { NavLink } from "react-router-dom";
import { api, token } from "../api";
import { usePoll } from "../hooks";
import { toggleTheme } from "../theme";
import { Badge, Toasts } from "./ui";

const nav = [
  { to: "/", label: "Overview" },
  { to: "/keys", label: "Keys" },
  { to: "/logs", label: "Logs" },
  { to: "/cache", label: "Cache" },
];

function HealthBadge() {
  const { data, error } = usePoll(() => api<{ status: string }>("/health"), 10000);
  if (error) return <Badge color="red">gateway unreachable</Badge>;
  if (!data) return <Badge color="gray">checking…</Badge>;
  return <Badge color="green">gateway healthy</Badge>;
}

export function Layout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <aside className="flex w-52 shrink-0 flex-col border-r border-slate-200 bg-white px-3 py-5 dark:border-slate-800 dark:bg-slate-900">
        <div className="mb-6 flex items-center gap-2 px-2">
          <span className="text-lg text-violet-500">▲</span>
          <span className="text-lg font-bold tracking-tight">Prism</span>
        </div>
        <nav className="space-y-1">
          {nav.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.to === "/"}
              className={({ isActive }) =>
                `block rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                  isActive
                    ? "bg-violet-100 text-violet-700 dark:bg-violet-950 dark:text-violet-300"
                    : "text-slate-600 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800"
                }`
              }
            >
              {n.label}
            </NavLink>
          ))}
        </nav>
        <div className="mt-auto space-y-2 px-2 text-xs text-slate-500">
          <button onClick={toggleTheme} className="block hover:text-slate-700 dark:hover:text-slate-300">
            ◐ theme
          </button>
          <button
            onClick={() => { token.clear(); location.reload(); }}
            className="block hover:text-slate-700 dark:hover:text-slate-300"
          >
            ⏻ disconnect
          </button>
        </div>
      </aside>
      <div className="flex-1">
        <header className="flex items-center justify-end border-b border-slate-200 bg-white px-6 py-3 dark:border-slate-800 dark:bg-slate-900">
          <HealthBadge />
        </header>
        <main className="mx-auto max-w-6xl p-6">{children}</main>
      </div>
      <Toasts />
    </div>
  );
}
