"use client";

import React, { useState, useEffect, useCallback } from "react";
import { AnimatePresence } from "framer-motion";
import posthog from "posthog-js";
import { RefreshCw } from "lucide-react";
import {
  OverviewData, ShotDistribution, FlawHotspot, Athlete, RecentSession,
  TimelineDay, HealthTelemetry, TabId, MonitoringProvider
} from "@/types/admin";
import { AdminHeader } from "./components/AdminHeader";
import { AdminLoginModal } from "./components/AdminLoginModal";
import { OverviewTab } from "./components/OverviewTab";
import { ShotAnalyticsTab } from "./components/ShotAnalyticsTab";
import { AthleteRosterTab } from "./components/AthleteRosterTab";
import { RecentSessionsTab } from "./components/RecentSessionsTab";
import { InfrastructureTab } from "./components/InfrastructureTab";
import { MonitoringTab } from "./components/MonitoringTab";
import { API_BASE_URL, SESSION_STORAGE_KEY, getSessionToken } from "@/lib/api-config";

const ADMIN_KEY_STORAGE = "batcoach_admin_token"; // break-glass key, this tab only
const POLL_INTERVAL_MS = 30_000;

type VerifyResult = { ok: boolean; status: number; error?: string };

export default function AdminDashboardPage() {
  const [activeTab, setActiveTab] = useState<TabId>("overview");
  const [health, setHealth] = useState<HealthTelemetry | null>(null);
  const [overview, setOverview] = useState<OverviewData | null>(null);
  const [shotDist, setShotDist] = useState<ShotDistribution[]>([]);
  const [flaws, setFlaws] = useState<FlawHotspot[]>([]);
  const [athletes, setAthletes] = useState<Athlete[]>([]);
  const [athletesMeta, setAthletesMeta] = useState<{ total: number; truncated: boolean } | null>(null);
  const [sessions, setSessions] = useState<RecentSession[]>([]);
  const [timeline, setTimeline] = useState<TimelineDay[]>([]);
  const [monitoring, setMonitoring] = useState<MonitoringProvider[] | null>(null);
  const [monitoringError, setMonitoringError] = useState<string | null>(null);
  const [dataIssues, setDataIssues] = useState<string[]>([]);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [lastRefreshed, setLastRefreshed] = useState<string>("Loading...");

  // Security & Authentication State
  const [authToken, setAuthToken] = useState<string>("");
  const [authMethod, setAuthMethod] = useState<"google" | "token" | null>(null);
  const [adminEmail, setAdminEmail] = useState<string | null>(null);
  const [isAuthenticated, setIsAuthenticated] = useState<boolean | null>(null);
  const [inputToken, setInputToken] = useState<string>("");
  const [authError, setAuthError] = useState<string | null>(null);
  const [authNotice, setAuthNotice] = useState<string | null>(null);
  const [isVerifying, setIsVerifying] = useState<boolean>(false);

  const apiUrl = API_BASE_URL;

  // Ask the backend whether this credential grants admin access. The backend is the only
  // judge: nothing here decides who is an admin.
  const verifyCredential = useCallback(
    async (credential: string, kind: "session" | "token"): Promise<VerifyResult> => {
      try {
        const res = await fetch(`${apiUrl}/api/admin/verify`, {
          method: "POST",
          headers: { Authorization: `Bearer ${credential}` },
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.success === true) {
          setAuthToken(credential);
          setAuthMethod(data.method === "google" ? "google" : "token");
          setAdminEmail(typeof data.email === "string" ? data.email : null);
          setAuthError(null);
          setAuthNotice(null);
          setIsAuthenticated(true);
          if (kind === "token") sessionStorage.setItem(ADMIN_KEY_STORAGE, credential);
          return { ok: true, status: res.status };
        }
        return { ok: false, status: res.status, error: typeof data.error === "string" ? data.error : undefined };
      } catch {
        return { ok: false, status: 0, error: `Could not reach the backend at ${apiUrl}.` };
      }
    },
    [apiUrl]
  );

  // On load: prefer the Google session from the main site, then a key saved for this tab.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      const session = getSessionToken();
      if (session) {
        const r = await verifyCredential(session, "session");
        if (cancelled || r.ok) return;
        if (r.status === 403) {
          setAuthNotice("You are signed in with Google, but this account is not on the admin list.");
        } else if (r.status === 0) {
          setAuthError(r.error ?? null);
        } else if (r.error) {
          setAuthNotice(r.error);
        }
      }
      const stored = sessionStorage.getItem(ADMIN_KEY_STORAGE);
      if (stored) {
        const r = await verifyCredential(stored, "token");
        if (cancelled || r.ok) return;
        sessionStorage.removeItem(ADMIN_KEY_STORAGE);
      }
      if (!cancelled) setIsAuthenticated(false);
    })();
    return () => {
      cancelled = true;
    };
  }, [verifyCredential]);

  const handleLogout = () => {
    setAuthToken("");
    setAuthMethod(null);
    setAdminEmail(null);
    setIsAuthenticated(false);
    setInputToken("");
    setAuthError(null);
    setAuthNotice(null);
    sessionStorage.removeItem(ADMIN_KEY_STORAGE);
    if (authMethod === "google") {
      // The admin session IS the app session: signing out here signs out of the app too.
      if (posthog.__loaded) posthog.reset();
      localStorage.removeItem(SESSION_STORAGE_KEY);
      localStorage.removeItem("batcoach_user");
    }
  };

  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const key = inputToken.trim();
    if (!key) return;
    setIsVerifying(true);
    setAuthError(null);
    const r = await verifyCredential(key, "token");
    if (!r.ok) setAuthError(r.error || "Authentication failed.");
    setIsVerifying(false);
  };

  const fetchAll = useCallback(
    async (force = false) => {
      if (!authToken) return;
      // Do not poll (and keep the backend awake, and hit the monitoring APIs) from a background tab.
      if (!force && typeof document !== "undefined" && document.hidden) return;
      setIsRefreshing(true);
      const t0 = performance.now();
      const opts: RequestInit = {
        method: "GET",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${authToken}` },
        signal: AbortSignal.timeout(8000),
      };
      const get = (path: string) => fetch(`${apiUrl}${path}`, opts);
      const issues: string[] = [];

      try {
        // The first admin call goes out on its own. If the credential was revoked or has
        // expired we stop here instead of sending six more requests that would all be rejected.
        const [healthRes, overviewRes] = await Promise.allSettled([
          fetch(`${apiUrl}/health`, { method: "GET", signal: AbortSignal.timeout(8000) }),
          get("/api/admin/overview"),
        ]);

        const pingMs = Math.round(performance.now() - t0);
        if (healthRes.status === "fulfilled" && healthRes.value.ok) {
          const d = await healthRes.value.json();
          setHealth({ ...d, pingMs });
        } else {
          setHealth({ status: "offline", pingMs });
        }

        if (overviewRes.status === "fulfilled" && [401, 403, 429].includes(overviewRes.value.status)) {
          sessionStorage.removeItem(ADMIN_KEY_STORAGE);
          setIsAuthenticated(false);
          setAuthError(
            overviewRes.value.status === 429
              ? "Too many failed attempts from this address. Try again in a few minutes."
              : "Admin access ended (session expired or access revoked). Please sign in again."
          );
          return;
        }

        const rest = await Promise.allSettled([
          get("/api/admin/shot-distribution"),
          get("/api/admin/flaw-hotspots"),
          get("/api/admin/athletes"),
          get("/api/admin/sessions/recent"),
          get("/api/admin/timeline"),
          get("/api/admin/observability"),
        ]);
        const [shotsRes, flawsRes, athletesRes, sessionsRes, timelineRes, monitoringRes] = rest;

        // A failed call keeps the last good data on screen and is reported in the banner,
        // instead of being shown as zeros.
        const load = async <T,>(label: string, res: PromiseSettledResult<Response>, apply: (data: T) => void) => {
          if (res.status !== "fulfilled") {
            issues.push(`${label}: no response`);
          } else if (!res.value.ok) {
            issues.push(`${label}: HTTP ${res.value.status}`);
          } else {
            apply((await res.value.json()) as T);
          }
        };

        await load<{ overview?: OverviewData }>("Overview", overviewRes, (d) => d.overview && setOverview(d.overview));
        await load<{ distribution?: ShotDistribution[] }>("Shots", shotsRes, (d) => d.distribution && setShotDist(d.distribution));
        await load<{ hotspots?: FlawHotspot[] }>("Flaws", flawsRes, (d) => d.hotspots && setFlaws(d.hotspots));
        await load<{ athletes?: Athlete[]; total?: number; truncated?: boolean }>("Athletes", athletesRes, (d) => {
          if (!d.athletes) return;
          setAthletes(d.athletes);
          setAthletesMeta({ total: d.total ?? d.athletes.length, truncated: !!d.truncated });
        });
        await load<{ sessions?: RecentSession[] }>("Sessions", sessionsRes, (d) => d.sessions && setSessions(d.sessions));
        await load<{ timeline?: TimelineDay[] }>("Timeline", timelineRes, (d) => d.timeline && setTimeline(d.timeline));

        if (monitoringRes.status === "fulfilled" && monitoringRes.value.ok) {
          const d = await monitoringRes.value.json();
          setMonitoring(d.providers || []);
          setMonitoringError(null);
        } else if (monitoringRes.status === "fulfilled") {
          setMonitoringError(`The backend could not load monitoring data (HTTP ${monitoringRes.value.status}).`);
        } else {
          setMonitoringError("Could not reach the backend monitoring endpoint. Check the backend connection and refresh.");
        }
      } catch {
        setHealth(null);
        issues.push("The backend did not respond");
      } finally {
        setDataIssues(issues);
        setIsRefreshing(false);
        setLastRefreshed(new Date().toLocaleTimeString());
      }
    },
    [apiUrl, authToken]
  );

  useEffect(() => {
    if (!isAuthenticated || !authToken) return;
    fetchAll(true);
    const interval = setInterval(() => fetchAll(), POLL_INTERVAL_MS);
    const onVisible = () => {
      if (!document.hidden) fetchAll();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(interval);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [fetchAll, isAuthenticated, authToken]);

  const isOnline = health?.status === "online";
  const dbConnected = health?.database === "connected";

  return (
    <div className="min-h-screen bg-[#08080a] text-zinc-100 font-sans antialiased selection:bg-emerald-500/20 selection:text-emerald-400">
      <AdminHeader
        isOnline={isOnline}
        isAuthenticated={isAuthenticated}
        lastRefreshed={lastRefreshed}
        isRefreshing={isRefreshing}
        activeTab={activeTab}
        setActiveTab={setActiveTab}
        onRefresh={() => fetchAll(true)}
        onLogout={handleLogout}
        identity={authMethod === "google" ? adminEmail : authMethod === "token" ? "Access key" : null}
      />

      {/* Auth Checking Session Loader */}
      {isAuthenticated === null && (
        <div className="min-h-[70vh] flex flex-col items-center justify-center gap-3">
          <RefreshCw className="w-6 h-6 animate-spin text-emerald-400" />
          <span className="text-xs font-mono text-zinc-500">
            Checking terminal security session...
          </span>
        </div>
      )}

      {/* Auth Gate When Locked */}
      {isAuthenticated === false && (
        <AdminLoginModal
          inputToken={inputToken}
          setInputToken={setInputToken}
          onSubmit={handleAuthSubmit}
          isVerifying={isVerifying}
          authError={authError}
          notice={authNotice}
        />
      )}

      {/* Dashboard When Authenticated */}
      {isAuthenticated === true && (
        <main className="max-w-[1440px] mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-6">
          {dataIssues.length > 0 && (
            <div
              role="alert"
              className="rounded-xl border border-amber-500/30 bg-amber-950/30 px-4 py-3 text-xs font-mono text-amber-200 leading-relaxed"
            >
              <strong className="text-amber-100">Some data could not be loaded.</strong> What you see may be
              out of date or incomplete. ({dataIssues.join(" · ")})
            </div>
          )}
          <AnimatePresence mode="wait">
            {activeTab === "overview" && (
              <OverviewTab
                key="overview"
                overview={overview}
                health={health}
                timeline={timeline}
                shotDist={shotDist}
                flaws={flaws}
              />
            )}
            {activeTab === "shots" && (
              <ShotAnalyticsTab key="shots" shotDist={shotDist} flaws={flaws} />
            )}
            {activeTab === "athletes" && (
              <AthleteRosterTab
                key="athletes"
                athletes={athletes}
                total={athletesMeta?.total}
                truncated={athletesMeta?.truncated}
              />
            )}
            {activeTab === "sessions" && (
              <RecentSessionsTab key="sessions" sessions={sessions} />
            )}
            {activeTab === "infra" && (
              <InfrastructureTab
                key="infra"
                health={health}
                isOnline={isOnline}
                dbConnected={dbConnected}
                authMethod={authMethod}
                adminEmail={adminEmail}
              />
            )}
            {activeTab === "monitoring" && <MonitoringTab key="monitoring" providers={monitoring} error={monitoringError} />}
          </AnimatePresence>
        </main>
      )}

      {/* Custom scrollbar styles */}
      <style jsx global>{`
        .custom-scrollbar::-webkit-scrollbar {
          width: 4px;
        }
        .custom-scrollbar::-webkit-scrollbar-track {
          background: transparent;
        }
        .custom-scrollbar::-webkit-scrollbar-thumb {
          background: #3f3f46;
          border-radius: 4px;
        }
        .custom-scrollbar::-webkit-scrollbar-thumb:hover {
          background: #52525b;
        }
      `}</style>
    </div>
  );
}
