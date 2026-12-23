"use client";

import { useEffect, ReactNode } from "react";
import posthog from "posthog-js";
import { PostHogProvider as PHProvider } from "posthog-js/react";
import { API_BASE_URL } from "@/lib/api-config";

export function PostHogProvider({ children }: { children: ReactNode }) {
  useEffect(() => {
    const posthogKey =
      process.env.NEXT_PUBLIC_POSTHOG_PROJECT_TOKEN ||
      process.env.NEXT_PUBLIC_POSTHOG_KEY;
    const posthogHost = process.env.NEXT_PUBLIC_POSTHOG_HOST || "https://us.i.posthog.com";

    if (!posthogKey) {
      return;
    }

    if (typeof window !== "undefined" && !posthog.__loaded) {
      posthog.init(posthogKey, {
        api_host: posthogHost,
        // Sends the PostHog distinct/session id to the backend so its events join the same person.
        tracing_headers: [new URL(API_BASE_URL, window.location.origin).hostname],
        defaults: "2026-08-30",
        person_profiles: "identified_only",
        capture_pageview: true,
        capture_pageleave: true,
        autocapture: true,
        // Uncaught errors and unhandled promise rejections.
        capture_exceptions: true,
        session_recording: {
          maskAllInputs: true,
          maskTextSelector: "[data-private]",
        },
      });
    }
  }, []);

  return <PHProvider client={posthog}>{children}</PHProvider>;
}
