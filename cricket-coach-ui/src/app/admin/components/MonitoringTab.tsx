"use client";

import { Activity, AlertTriangle, CheckCircle2, CircleDashed, ExternalLink } from "lucide-react";
import { motion } from "framer-motion";
import { MonitoringItem, MonitoringProvider } from "@/types/admin";

function timeAgo(iso?: string | null): string | null {
  if (!iso) return null;
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return null;
  const s = Math.max(0, Math.round((Date.now() - then) / 1000));
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

// Only ever link to https pages: the URL comes from a third-party API response.
function safeUrl(url?: string | null): string | null {
  return url && url.startsWith("https://") ? url : null;
}

const LEVEL_STYLE: Record<string, string> = {
  fatal: "bg-red-950/60 text-red-300 border-red-800/50",
  error: "bg-rose-950/50 text-rose-300 border-rose-800/40",
  warning: "bg-amber-950/50 text-amber-300 border-amber-800/40",
  info: "bg-sky-950/50 text-sky-300 border-sky-800/40",
};

function Issue({ item }: { item: MonitoringItem }) {
  const link = safeUrl(item.url);
  const seen = timeAgo(item.last_seen);
  const level = (item.level || "").toLowerCase();
  return (
    <li className="rounded-xl border border-zinc-800/70 bg-zinc-900/60 p-3">
      <div className="flex items-start gap-2 text-xs text-zinc-200">
        <Activity className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-400" />
        <span className="break-words min-w-0 flex-1">{item.title}</span>
        {link && (
          <a
            href={link}
            target="_blank"
            rel="noopener noreferrer"
            title="Open in the provider"
            className="shrink-0 text-zinc-500 hover:text-emerald-400 transition-colors"
          >
            <ExternalLink className="h-3.5 w-3.5" />
          </a>
        )}
      </div>
      {item.detail && <p className="mt-1 pl-5 text-[10px] text-zinc-500 break-words">{item.detail}</p>}
      <div className="mt-1.5 flex flex-wrap items-center gap-1.5 pl-5 text-[10px] font-mono">
        {level && (
          <span className={`px-1.5 py-0.5 rounded border ${LEVEL_STYLE[level] ?? "bg-zinc-800/60 text-zinc-300 border-zinc-700/60"}`}>
            {level}
          </span>
        )}
        {item.status && <span className="text-zinc-500">{item.status}</span>}
        {typeof item.count === "number" && <span className="text-zinc-400">{item.count.toLocaleString()}x</span>}
        {seen && <span className="text-zinc-500">last seen {seen}</span>}
      </div>
    </li>
  );
}

export function MonitoringTab({ providers, error }: { providers: MonitoringProvider[] | null; error: string | null }) {
  return (
    <motion.section key="monitoring" initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -12 }} className="space-y-5">
      <div>
        <h2 className="text-lg font-semibold text-white">Observability</h2>
        <p className="text-xs text-zinc-500">Open errors and issues from your monitoring providers, last 14 days (refreshed every minute).</p>
      </div>
      {!providers && !error && <p className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-5 text-sm text-zinc-400">Waiting for monitoring data…</p>}
      {error && <p role="alert" className="rounded-xl border border-amber-700/50 bg-amber-950/30 p-4 text-sm text-amber-200">{error}</p>}
      <div className="grid gap-4 lg:grid-cols-3">
        {(providers || []).map((provider) => {
          const connected = provider.status === "connected";
          const configured = provider.status !== "not_configured";
          const Icon = connected ? CheckCircle2 : configured ? AlertTriangle : CircleDashed;
          return (
            <article key={provider.provider} className="rounded-2xl border border-zinc-800 bg-zinc-950/60 p-5 space-y-4">
              <header className="flex items-center justify-between">
                <h3 className="font-semibold text-white">{provider.provider}</h3>
                <span className={`flex items-center gap-1.5 text-[10px] uppercase tracking-wide ${connected ? "text-emerald-400" : configured ? "text-amber-400" : "text-zinc-500"}`}>
                  <Icon className="h-3.5 w-3.5" />
                  {connected ? "Connected" : configured ? "Unavailable" : "Setup needed"}
                </span>
              </header>
              {provider.message && <p className="text-xs leading-relaxed text-zinc-400">{provider.message}</p>}
              <ul className="space-y-2">
                {provider.items.slice(0, 10).map((item, index) => (
                  <Issue key={item.id || index} item={item} />
                ))}
              </ul>
            </article>
          );
        })}
      </div>
    </motion.section>
  );
}
