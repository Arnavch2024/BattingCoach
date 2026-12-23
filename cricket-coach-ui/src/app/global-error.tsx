"use client";

import { useEffect } from "react";
import NextError from "next/error";
import posthog from "posthog-js";

// React render errors are caught by Next.js and never reach window.onerror, so report them here.
export default function GlobalError({ error }: { error: Error & { digest?: string } }) {
  useEffect(() => {
    if (posthog.__loaded) {
      posthog.captureException(error);
    }
  }, [error]);

  return (
    <html lang="en">
      <body>
        <NextError statusCode={0} />
      </body>
    </html>
  );
}
