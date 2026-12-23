// Browser-side Sentry. Next.js loads this file automatically before the app hydrates; the old
// root-level sentry.client.config.ts was never loaded (nothing in next.config wires it), which is
// why no frontend error ever reached Sentry.
import * as Sentry from "@sentry/nextjs";

const dsn = process.env.NEXT_PUBLIC_SENTRY_DSN;

if (dsn) {
  Sentry.init({
    dsn,
    environment: process.env.NEXT_PUBLIC_APP_ENV || process.env.NODE_ENV || "development",
    // Errors are always sent; performance traces are sampled to stay inside the free quota.
    tracesSampleRate: 0.2,
  });
}

export const onRouterTransitionStart = Sentry.captureRouterTransitionStart;
