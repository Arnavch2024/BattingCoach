import type { NextConfig } from "next";
import path from "path";

// Third-party telemetry hosts. They are derived from the same NEXT_PUBLIC_* values the
// browser SDKs are initialised with, so the CSP cannot drift from the real configuration.
function datadogIntakeHost(site: string): string {
  // us5.datadoghq.com -> browser-intake-us5-datadoghq.com ; datadoghq.eu -> browser-intake-datadoghq.eu
  const i = site.lastIndexOf(".");
  return `browser-intake-${site.slice(0, i).replace(/\./g, "-")}${site.slice(i)}`;
}

function originOf(url: string | undefined): string {
  try {
    return url ? new URL(url).origin : "";
  } catch {
    return "";
  }
}

const DATADOG_SITE = (process.env.NEXT_PUBLIC_DATADOG_SITE || "us5.datadoghq.com").trim();
const DATADOG_INTAKE = `https://${datadogIntakeHost(DATADOG_SITE)}`;
// PostHog Cloud serves events from <region>.i.posthog.com and the recorder script from
// <region>-assets.i.posthog.com; a custom (reverse-proxy) host is added when configured.
const POSTHOG_HOSTS = ["https://*.posthog.com", originOf(process.env.NEXT_PUBLIC_POSTHOG_HOST)]
  .filter(Boolean)
  .join(" ");

const CSP_HEADER = `
  default-src 'self';
  script-src 'self' 'unsafe-eval' 'unsafe-inline' https://accounts.google.com/gsi/client https://apis.google.com https://*.vercel-analytics.com https://va.vercel-scripts.com ${POSTHOG_HOSTS};
  style-src 'self' 'unsafe-inline' https://accounts.google.com/gsi/style https://fonts.googleapis.com;
  font-src 'self' https://fonts.gstatic.com data:;
  img-src 'self' data: blob: https://images.unsplash.com https://lh3.googleusercontent.com;
  connect-src 'self' http://localhost:8888 http://127.0.0.1:8888 ws://localhost:8888 ws://127.0.0.1:8888 https://*.azurecontainerapps.io wss://*.azurecontainerapps.io https://*.supabase.co wss://*.supabase.co https://*.sentry.io https://*.datadoghq.com ${DATADOG_INTAKE} ${POSTHOG_HOSTS} https://accounts.google.com/gsi/ https://apis.google.com https://*.vercel-analytics.com https://va.vercel-scripts.com;
  manifest-src 'self' https://vercel.com;
  frame-src 'self' https://accounts.google.com/gsi/;
  media-src 'self' blob: data:;
  worker-src 'self' blob:;
  object-src 'none';
  base-uri 'self';
  form-action 'self';
  frame-ancestors 'none';
`.replace(/\s{2,}/g, ' ').trim();

const nextConfig: NextConfig = {
  reactStrictMode: false,
  turbopack: {
    root: path.resolve(__dirname),
  },
  async headers() {
    return [
      {
        // The admin console is not for search engines or shared caches.
        source: "/admin/:path*",
        headers: [
          { key: "X-Robots-Tag", value: "noindex, nofollow, noarchive" },
          { key: "Cache-Control", value: "no-store" },
        ],
      },
      {
        source: "/(.*)",
        headers: [
          {
            key: "Content-Security-Policy",
            value: CSP_HEADER,
          },
          {
            key: "Strict-Transport-Security",
            value: "max-age=63072000; includeSubDomains; preload",
          },
          {
            key: "X-Content-Type-Options",
            value: "nosniff",
          },
          {
            key: "X-Frame-Options",
            value: "DENY",
          },
          {
            key: "X-XSS-Protection",
            value: "1; mode=block",
          },
          {
            key: "Referrer-Policy",
            value: "strict-origin-when-cross-origin",
          },
          {
            key: "Permissions-Policy",
            value: "camera=(self), microphone=(), geolocation=(), browsing-topics=()",
          },
          {
            key: "X-DNS-Prefetch-Control",
            value: "on",
          },
        ],
      },
    ];
  },
};

export default nextConfig;
