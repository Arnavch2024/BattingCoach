// Centralized API and WebSocket URL configuration
// In local dev, falls back to localhost:8888. In Vercel, uses NEXT_PUBLIC_API_URL and NEXT_PUBLIC_WS_URL.

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8888"
).replace(/\/+$/, "");

export const WS_BASE_URL = (
  process.env.NEXT_PUBLIC_WS_URL || "ws://127.0.0.1:8888/ws"
).replace(/\/+$/, "");

// Session token issued by the backend after it verifies the Google ID token.
export const SESSION_STORAGE_KEY = "batcoach_session";

export function getSessionToken(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem(SESSION_STORAGE_KEY);
}

// Auth headers for athlete API calls. X-Athlete-Email is only honoured by a
// backend started with ALLOW_INSECURE_EMAIL_AUTH=1 (local dev).
export function authHeaders(email?: string): Record<string, string> {
  const headers: Record<string, string> = {};
  const token = getSessionToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (email) headers["X-Athlete-Email"] = email;
  return headers;
}
