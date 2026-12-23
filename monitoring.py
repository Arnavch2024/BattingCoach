"""Read recent errors/issues from Sentry, Datadog and PostHog for the admin console.

Every provider function takes an environment mapping (``os.environ`` in production) and
returns ``(items, note)`` where each item has the same shape (see ``monitoring_item``), so the
console renders all providers identically. Pure stdlib; the HTTP call is injectable for tests.

Verified against the real service: Sentry (organization issues endpoint).
Written from the vendor docs but NOT yet exercised with real credentials: Datadog Error
Tracking search and PostHog error-tracking issues. Their failures are reported to the console
as "HTTP <code>" rather than hidden.
"""
from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Dict, List, Mapping, Optional, Tuple
from urllib.parse import quote, urlencode

LOOKBACK_DAYS = 14

NOT_CONFIGURED: Dict[str, str] = {
    "Sentry": "Set SENTRY_AUTH_TOKEN (read access), SENTRY_ORG and SENTRY_PROJECT.",
    "Datadog": "Set DD_API_KEY and DD_APP_KEY (a Datadog application key) to read Error Tracking issues.",
    "PostHog": "Set POSTHOG_PERSONAL_API_KEY (error_tracking:read) and POSTHOG_PROJECT_ID.",
}
_REQUIRED: Dict[str, Tuple[str, ...]] = {
    "Sentry": ("SENTRY_AUTH_TOKEN", "SENTRY_ORG", "SENTRY_PROJECT"),
    "Datadog": ("DD_API_KEY", "DD_APP_KEY"),
    "PostHog": ("POSTHOG_PERSONAL_API_KEY", "POSTHOG_PROJECT_ID"),
}

Http = Callable[..., object]


def is_configured(provider: str, env: Mapping[str, str]) -> bool:
    return all((env.get(k) or "").strip() for k in _REQUIRED[provider])


def http_json(url: str, headers: Optional[dict] = None, body: Optional[dict] = None, timeout: int = 8):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = {"Accept": "application/json", **(headers or {})}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def iso_from_ms(value) -> Optional[str]:
    try:
        return datetime.fromtimestamp(int(value) / 1000.0, tz=timezone.utc).isoformat(timespec="seconds")
    except Exception:
        return None


def monitoring_item(id_, title, *, detail=None, level=None, status=None, count=None, last_seen=None, url=None) -> dict:
    """One shape for every provider."""
    try:
        count = int(count) if count is not None else None
    except (TypeError, ValueError):
        count = None
    return {
        "id": str(id_),
        "title": str(title or "Untitled issue")[:300],
        "detail": str(detail)[:300] if detail else None,
        "level": level,
        "status": status,
        "count": count,
        "last_seen": last_seen,
        "url": url,
    }


def sentry_issues(env: Mapping[str, str], http: Http = http_json) -> Tuple[List[dict], Optional[str]]:
    org, project = env.get("SENTRY_ORG", ""), env.get("SENTRY_PROJECT", "")
    query = urlencode({"project": project, "query": "is:unresolved", "statsPeriod": f"{LOOKBACK_DAYS}d",
                       "sort": "date", "limit": "10"})
    url = f"https://sentry.io/api/0/organizations/{quote(org, safe='')}/issues/?{query}"
    issues = http(url, {"Authorization": f"Bearer {env.get('SENTRY_AUTH_TOKEN', '')}"})
    items = [
        monitoring_item(
            i.get("id"), i.get("title"), detail=i.get("culprit"), level=i.get("level"), status=i.get("status"),
            count=i.get("count"), last_seen=i.get("lastSeen"), url=i.get("permalink"),
        )
        for i in (issues if isinstance(issues, list) else [])
    ]
    return items, (f"No unresolved issues in the last {LOOKBACK_DAYS} days." if not items else None)


def datadog_issues(env: Mapping[str, str], http: Http = http_json, now: Optional[float] = None) -> Tuple[List[dict], Optional[str]]:
    site = (env.get("DD_SITE") or "us5.datadoghq.com").strip()
    now_ms = int((time.time() if now is None else now) * 1000)
    body = {"data": {"type": "search_request", "attributes": {
        "query": "*", "from": now_ms - LOOKBACK_DAYS * 24 * 3600 * 1000, "to": now_ms,
        "persona": "ALL", "order_by": "TOTAL_COUNT", "states": ["OPEN"],
    }}}
    headers = {"DD-API-KEY": env.get("DD_API_KEY", ""), "DD-APPLICATION-KEY": env.get("DD_APP_KEY", "")}
    payload = http(f"https://api.{site}/api/v2/error-tracking/issues/search?include=issue", headers, body)
    payload = payload if isinstance(payload, dict) else {}
    issues = {i.get("id"): i.get("attributes") or {} for i in payload.get("included", []) if i.get("type") == "issue"}
    ui = f"https://{site}" if site.count(".") >= 2 else f"https://app.{site}"
    items = []
    for row in payload.get("data", []):
        issue_id = (((row.get("relationships") or {}).get("issue") or {}).get("data") or {}).get("id") or row.get("id")
        attrs = issues.get(issue_id, {})
        items.append(monitoring_item(
            issue_id, attrs.get("error_message") or attrs.get("error_type"),
            detail=" · ".join(x for x in (attrs.get("error_type"), attrs.get("service")) if x),
            level="error", status=(attrs.get("state") or "").lower() or None,
            count=(row.get("attributes") or {}).get("total_count"), last_seen=iso_from_ms(attrs.get("last_seen")),
            url=f"{ui}/error-tracking/issue/{issue_id}",
        ))
    return items, (f"No open Error Tracking issues in the last {LOOKBACK_DAYS} days." if not items else None)


def posthog_issues(env: Mapping[str, str], http: Http = http_json) -> Tuple[List[dict], Optional[str]]:
    host = (env.get("POSTHOG_HOST") or "https://us.i.posthog.com").rstrip("/")
    # The ingestion host (us.i.posthog.com) takes events; the API lives on us.posthog.com.
    api_host = host.replace(".i.posthog.com", ".posthog.com")
    project = quote(env.get("POSTHOG_PROJECT_ID", ""), safe="")
    url = f"{api_host}/api/environments/{project}/error_tracking/issues/?" + urlencode({"limit": "10", "status": "active"})
    payload = http(url, {"Authorization": f"Bearer {env.get('POSTHOG_PERSONAL_API_KEY', '')}"})
    results = payload.get("results", []) if isinstance(payload, dict) else []
    items = []
    for r in results:
        agg = r.get("aggregations") or {}
        items.append(monitoring_item(
            r.get("id"), r.get("name") or r.get("description"),
            detail=r.get("description") if r.get("name") else None,
            level="error", status=r.get("status"), count=agg.get("occurrences"), last_seen=r.get("last_seen"),
            url=f"{api_host}/project/{project}/error_tracking/{r.get('id')}",
        ))
    return items, ("No active error-tracking issues." if not items else None)
