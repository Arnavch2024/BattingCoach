"""monitoring.py: request shapes sent to each provider and normalisation of their responses."""
import os
import sys
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import monitoring as m  # noqa: E402


class Recorder:
    """Stands in for the HTTP call; records what would be sent and returns a canned reply."""

    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def __call__(self, url, headers=None, body=None, timeout=8):
        self.calls.append((url, headers or {}, body))
        return self.reply


SENTRY_ENV = {"SENTRY_AUTH_TOKEN": "tok", "SENTRY_ORG": "my org", "SENTRY_PROJECT": "batcoach-ai"}
DD_ENV = {"DD_API_KEY": "api", "DD_APP_KEY": "app", "DD_SITE": "us5.datadoghq.com"}
PH_ENV = {"POSTHOG_PERSONAL_API_KEY": "phx", "POSTHOG_PROJECT_ID": "123", "POSTHOG_HOST": "https://us.i.posthog.com"}


# ── configuration ────────────────────────────────────────────────────────────────────
def test_is_configured_needs_every_key_and_ignores_blanks():
    assert m.is_configured("Sentry", SENTRY_ENV)
    assert not m.is_configured("Sentry", {**SENTRY_ENV, "SENTRY_ORG": "  "})
    assert not m.is_configured("Datadog", {"DD_API_KEY": "api"})        # API key alone cannot read issues
    assert not m.is_configured("PostHog", {"POSTHOG_PERSONAL_API_KEY": "x"})
    assert set(m.NOT_CONFIGURED) == {"Sentry", "Datadog", "PostHog"}


# ── Sentry (shape confirmed against the real API) ───────────────────────────────────
SENTRY_REPLY = [{
    "id": "7913894992", "title": "TypeError: x is undefined", "culprit": "app/page.tsx", "level": "error",
    "status": "unresolved", "count": "150", "lastSeen": "2026-12-23T04:43:06Z",
    "permalink": "https://org.sentry.io/issues/7913894992/", "project": {"id": "2", "slug": "batcoach-ai"},
}]


def test_sentry_request_uses_the_organization_endpoint_and_bearer_token():
    rec = Recorder(SENTRY_REPLY)
    m.sentry_issues(SENTRY_ENV, rec)
    url, headers, body = rec.calls[0]
    parsed = urlparse(url)
    assert parsed.path == "/api/0/organizations/my%20org/issues/" and parsed.netloc == "sentry.io"
    q = parse_qs(parsed.query)
    assert q["project"] == ["batcoach-ai"] and q["query"] == ["is:unresolved"] and q["statsPeriod"] == ["14d"]
    assert headers["Authorization"] == "Bearer tok" and body is None


def test_sentry_items_are_normalised_with_numeric_count():
    items, note = m.sentry_issues(SENTRY_ENV, Recorder(SENTRY_REPLY))
    assert note is None
    assert items == [{
        "id": "7913894992", "title": "TypeError: x is undefined", "detail": "app/page.tsx", "level": "error",
        "status": "unresolved", "count": 150, "last_seen": "2026-12-23T04:43:06Z",
        "url": "https://org.sentry.io/issues/7913894992/",
    }]


def test_sentry_empty_result_says_so_instead_of_looking_broken():
    items, note = m.sentry_issues(SENTRY_ENV, Recorder([]))
    assert items == [] and "No unresolved issues" in note


def test_sentry_unexpected_payload_does_not_crash():
    assert m.sentry_issues(SENTRY_ENV, Recorder({"detail": "oops"}))[0] == []


# ── Datadog (from the vendor docs; not yet run with real keys) ──────────────────────
DD_REPLY = {
    "data": [{"id": "r1", "type": "error_tracking_search_result", "attributes": {"total_count": 42},
              "relationships": {"issue": {"data": {"id": "iss-1", "type": "issue"}}}}],
    "included": [{"id": "iss-1", "type": "issue", "attributes": {
        "error_message": "Connection refused", "error_type": "builtins.ConnectionError", "service": "batcoach-backend",
        "first_seen": 1_700_000_000_000, "last_seen": 1_800_000_000_000, "state": "OPEN"}}],
}


def test_datadog_request_body_follows_the_documented_schema():
    rec = Recorder(DD_REPLY)
    m.datadog_issues(DD_ENV, rec, now=1_800_000_000)
    url, headers, body = rec.calls[0]
    assert url.startswith("https://api.us5.datadoghq.com/api/v2/error-tracking/issues/search")
    assert headers["DD-API-KEY"] == "api" and headers["DD-APPLICATION-KEY"] == "app"
    attrs = body["data"]["attributes"]
    assert body["data"]["type"] == "search_request"
    assert attrs["to"] == 1_800_000_000_000 and attrs["to"] - attrs["from"] == 14 * 24 * 3600 * 1000   # ms, not seconds
    assert attrs["persona"] == "ALL" and attrs["query"] == "*"


def test_datadog_items_are_joined_from_data_and_included():
    items, _ = m.datadog_issues(DD_ENV, Recorder(DD_REPLY), now=1)
    assert items[0]["title"] == "Connection refused"
    assert items[0]["detail"] == "builtins.ConnectionError · batcoach-backend"
    assert items[0]["count"] == 42 and items[0]["status"] == "open"
    assert items[0]["last_seen"] == "2027-01-15T08:00:00+00:00"
    assert items[0]["url"] == "https://us5.datadoghq.com/error-tracking/issue/iss-1"


def test_datadog_ui_host_for_the_default_site():
    items, _ = m.datadog_issues({**DD_ENV, "DD_SITE": "datadoghq.com"}, Recorder(DD_REPLY), now=1)
    assert items[0]["url"].startswith("https://app.datadoghq.com/")


def test_datadog_missing_included_still_yields_an_item():
    reply = {"data": [{"id": "r1", "attributes": {"total_count": 3},
                       "relationships": {"issue": {"data": {"id": "iss-9"}}}}], "included": []}
    items, _ = m.datadog_issues(DD_ENV, Recorder(reply), now=1)
    assert len(items) == 1 and items[0]["title"] == "Untitled issue" and items[0]["count"] == 3


# ── PostHog (from the vendor docs; not yet run with real keys) ──────────────────────
PH_REPLY = {"results": [{"id": "abc", "name": "ReferenceError", "description": "foo is not defined",
                         "status": "active", "last_seen": "2026-12-22T10:00:00Z",
                         "aggregations": {"occurrences": 7, "sessions": 3, "users": 2}}]}


def test_posthog_uses_the_api_host_not_the_ingestion_host():
    rec = Recorder(PH_REPLY)
    m.posthog_issues(PH_ENV, rec)
    url, headers, _ = rec.calls[0]
    assert url.startswith("https://us.posthog.com/api/environments/123/error_tracking/issues/")
    assert headers["Authorization"] == "Bearer phx"


def test_posthog_items_are_normalised():
    items, _ = m.posthog_issues(PH_ENV, Recorder(PH_REPLY))
    assert items[0]["title"] == "ReferenceError" and items[0]["detail"] == "foo is not defined"
    assert items[0]["count"] == 7 and items[0]["status"] == "active"
    assert items[0]["url"] == "https://us.posthog.com/project/123/error_tracking/abc"


def test_posthog_eu_and_custom_hosts():
    rec = Recorder({"results": []})
    m.posthog_issues({**PH_ENV, "POSTHOG_HOST": "https://eu.i.posthog.com/"}, rec)
    assert rec.calls[0][0].startswith("https://eu.posthog.com/")
    rec = Recorder({"results": []})
    m.posthog_issues({**PH_ENV, "POSTHOG_HOST": "https://ph.mycorp.example"}, rec)
    assert rec.calls[0][0].startswith("https://ph.mycorp.example/")


def test_posthog_project_id_cannot_inject_into_the_path():
    rec = Recorder({"results": []})
    m.posthog_issues({**PH_ENV, "POSTHOG_PROJECT_ID": "1/../../admin"}, rec)
    assert "/../" not in rec.calls[0][0]


# ── shared behaviour ─────────────────────────────────────────────────────────────────
def test_item_shape_is_identical_across_providers():
    shapes = {
        frozenset(m.sentry_issues(SENTRY_ENV, Recorder(SENTRY_REPLY))[0][0]),
        frozenset(m.datadog_issues(DD_ENV, Recorder(DD_REPLY), now=1)[0][0]),
        frozenset(m.posthog_issues(PH_ENV, Recorder(PH_REPLY))[0][0]),
    }
    assert len(shapes) == 1


def test_bad_counts_and_long_titles_are_tamed():
    item = m.monitoring_item(1, "x" * 5000, detail="d" * 5000, count="not a number")
    assert len(item["title"]) == 300 and len(item["detail"]) == 300 and item["count"] is None
    assert m.monitoring_item(1, None)["title"] == "Untitled issue"
