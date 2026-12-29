#!/usr/bin/env python3
"""Bounded, anonymous, read-only release admission for SZL Frontier Console.

A functioning HTTP endpoint or a SHA-256 header is NOT a signed model receipt.
Never treat snapshot fleet data or malformed browser JavaScript as production green.
No tokens, private keys, local caches, Docker, training, or Git worktrees are touched.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

if __name__ == "__main__" and not __package__:
    from review_contract import review_matches
else:
    from tools.review_contract import review_matches

ROOT = Path(__file__).resolve().parents[1]
SPACE = "SZLHOLDINGS/frontier-console"
SPACE_API = "https://huggingface.co/api/spaces/" + SPACE
SPACE_HUB = "https://huggingface.co/spaces/" + SPACE
LIVE_URL = "https://szlholdings-frontier-console.hf.space"
ENDPOINTS = ("health", "estate", "hf", "fleet", "mesh", "governance")
VIEWER = {"css": "text/css", "js": "text/javascript"}
MAX_BODY = 2_000_000
TIMEOUT_S = 8
MAX_TIMESTAMP_AGE_S = 900
SHA40 = re.compile(r"^[0-9a-f]{40}$")
SHA256_HEADER = re.compile(r"^sha256:([0-9a-f]{64})$")
MAX_SCRIPT_BLOCKS = 256
SCRIPT = re.compile(
    rb"<script(?P<attrs>\s[^>]*)?>(?P<body>.*?)</script\s*>", re.I | re.S
)
SCRIPT_TYPE = re.compile(
    rb"""(?:^|\s)type\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I
)
CLASSIC_JAVASCRIPT_TYPES = frozenset(
    {
        b"",
        b"text/javascript",
        b"application/javascript",
        b"text/ecmascript",
        b"application/ecmascript",
    }
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _NoLiveRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("live endpoint redirected")


class _ViewerLinks(HTMLParser):
    """Inspect markup only. Never turn a URL from a page into a probe target."""

    def __init__(self):
        super().__init__()
        self.css = []
        self.js = []
        self.has_base = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "base" and "href" in values:
            self.has_base = True
        if tag == "link" and "stylesheet" in (values.get("rel") or "").lower().split():
            self.css.append(values.get("href"))
        if tag == "script":
            self.js.append(values.get("src"))

    def linked(self, suffix):
        links = self.css if suffix == "css" else self.js
        name = "szl-space-hologram." + suffix
        return not self.has_base and sum(ref in (name, "./" + name, "/" + name) for ref in links) == 1


def fetch(url: str) -> tuple[bytes, dict[str, str]]:
    """Fetch a fixed, public URL; reject oversized or non-200 responses."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "szl-frontier-live-admission/1", "Accept": "*/*"}
    )
    # Hub resolve URLs may redirect to storage. Live routes must serve directly.
    opener = (urllib.request.build_opener(_NoLiveRedirect()).open
              if url.startswith(LIVE_URL + "/") else urllib.request.urlopen)
    with opener(request, timeout=TIMEOUT_S) as response:
        status = response.status
        if status != 200:
            raise ValueError("HTTP status not 200")
        data = response.read(MAX_BODY + 1)
        if len(data) > MAX_BODY:
            raise ValueError("response exceeds bounded byte limit")
        return data, {key.lower(): value for key, value in response.headers.items()}


def parse_envelope(body: bytes, headers: dict[str, str]) -> dict[str, Any]:
    """Check exact bytes then parse the API envelope; no claims about source signatures."""
    header = str(headers.get("x-szl-receipt", "")).strip().lower()
    if not SHA256_HEADER.fullmatch(header):
        raise ValueError("missing or malformed response hash")
    if header != "sha256:" + sha256(body):
        raise ValueError("response hash mismatch")
    doc = json.loads(body)
    if not isinstance(doc, dict) or doc.get("status") != "OK":
        raise ValueError("not an OK API envelope")
    if not isinstance(doc.get("data"), dict):
        raise ValueError("API payload is not an object")
    return doc


def timestamp_fresh(ts: Any, *, now: datetime) -> bool:
    if not isinstance(ts, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", ts):
        return False
    try:
        stamp = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    age_s = (now - stamp).total_seconds()
    return -120 <= age_s <= MAX_TIMESTAMP_AGE_S


def fleet_evidence(data: dict[str, Any], *, now: datetime) -> tuple[bool, str]:
    """Independently recompute coverage. A healthy API can serve old or partial data."""
    if data.get("source") != "live":
        return False, "live Salad listing unavailable"
    if not timestamp_fresh(data.get("ts"), now=now):
        return False, "missing, stale or invalid provider observation time"
    rows, coverage = data.get("active"), data.get("coverage")
    if not isinstance(rows, list) or not isinstance(coverage, dict):
        return False, "missing fleet evidence"
    total, parked = data.get("total_lanes"), data.get("parked_count")
    if (type(total) is not int or type(parked) is not int or parked < 0
            or total != parked + len(rows)):
        return False, "group totals do not reconcile"
    if not rows:
        return False, "no positive target available to verify running counts"
    names = set()
    observed = mismatched = 0
    for row in rows:
        if not isinstance(row, dict):
            return False, "invalid group"
        name, desired, running = row.get("lane"), row.get("replicas"), row.get("instances")
        if (not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,61}[a-z0-9]", name)
                or name in names or type(desired) is not int or not 0 < desired <= 2**31 - 1):
            return False, "invalid group identity or target"
        names.add(name)
        if type(running) is int and 0 <= running <= 2**31 - 1:
            observed += 1
            mismatched += running != desired
    if (coverage.get("metric") != "running_count" or coverage.get("state") != "COMPLETE"
            or type(coverage.get("requested")) is not int or coverage["requested"] != len(rows)
            or type(coverage.get("observed")) is not int or coverage["observed"] != observed
            or observed != len(rows)):
        return False, f"incomplete or inconsistent running counts ({observed}/{len(rows)})"
    if mismatched:
        return False, f"running counts differ from demand in {mismatched} groups"
    return True, f"reported running counts match all {observed} positive targets"


def _classic_javascript(attrs: bytes) -> bool:
    """Return whether a script tag carries classic executable JavaScript."""
    match = SCRIPT_TYPE.search(attrs)
    if not match:
        return True
    value = next((group for group in match.groups() if group is not None), b"")
    return value.strip().lower() in CLASSIC_JAVASCRIPT_TYPES


def script_syntax_ok(html: bytes) -> bool:
    """Check classic inline JavaScript in one shared browser lexical scope.

    Empty external asset tags are skipped. Data blocks such as JSON-LD and
    module blocks are outside this classic-script check. All classic blocks
    are combined before one bounded Node syntax check, which catches duplicate
    top-level let, const, and class declarations across blocks. A page with
    no classic inline JavaScript still fails closed.
    """
    matches = list(SCRIPT.finditer(html))
    if not matches or len(matches) > MAX_SCRIPT_BLOCKS:
        return False
    parts = [
        match.group("body")
        for match in matches
        if match.group("body").strip() and _classic_javascript(match.group("attrs") or b"")
    ]
    if not parts:
        return False
    try:
        p = subprocess.run(
            ["node", "--check", "-"],
            input=b"\n".join(parts),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0


def _result(checks: dict[str, dict[str, str]], name: str, ok: bool, detail: str) -> None:
    checks[name] = {"result": "PASS" if ok else "HOLD", "detail": detail}


def assess(
    *,
    root: Path = ROOT,
    read: Callable[[str], tuple[bytes, dict[str, str]]] = fetch,
    js_valid: Callable[[bytes], bool] = script_syntax_ok,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Collect independent public observations; failures are explicit HOLDs."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must have a time zone")
    checks: dict[str, dict[str, str]] = {}
    hub_sha = None
    hub_app = None
    canonical_app_sha = None
    hub_frontend = None
    checked_at = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def safe_read(name: str, url: str) -> bytes | None:
        try:
            body, _ = read(url)
            _result(checks, name, True, "anonymous HTTP 200, bounded read")
            return body
        except Exception as e:
            _result(checks, name, False, "public read unavailable (" + type(e).__name__ + ")")
            return None

    try:
        hub_data = safe_read("hub_metadata_read", SPACE_API)
        if hub_data is not None:
            meta = json.loads(hub_data)
            value = str(meta.get("sha", "")).lower()
            if SHA40.fullmatch(value):
                hub_sha = value
            _result(checks, "hub_revision", hub_sha is not None, "exact immutable Space SHA required")
            runtime = meta.get("runtime")
            runtime = runtime if isinstance(runtime, dict) else {}
            runtime_sha = runtime.get("sha")
            _result(
                checks, "runtime_revision_parity",
                hub_sha is not None and isinstance(runtime_sha, str)
                and bool(SHA40.fullmatch(runtime_sha)) and runtime_sha == hub_sha,
                "reported container runtime SHA must match immutable Hub revision",
            )
            _result(
                checks, "space_stage",
                runtime.get("stage") == "RUNNING",
                "Space metadata reports RUNNING (not proof of front-end execution)",
            )
        else:
            _result(checks, "hub_revision", False, "metadata unavailable")
            _result(checks, "runtime_revision_parity", False, "metadata unavailable")
            _result(checks, "space_stage", False, "metadata unavailable")
    except (ValueError, TypeError, AttributeError):
        _result(checks, "hub_revision", False, "malformed Space metadata")
        _result(checks, "runtime_revision_parity", False, "malformed Space metadata")
        _result(checks, "space_stage", False, "malformed Space metadata")

    for label, path in (("app", "app.py"), ("frontend", "static/index.html")):
        local = None
        try:
            local = (root / path).read_bytes()
            _result(checks, label + "_local", True, "source available; sha256=" + sha256(local))
        except OSError:
            _result(checks, label + "_local", False, "canonical GitHub checkout source missing")
        remote = (
            safe_read(label + "_pinned_hub_read", SPACE_HUB + "/resolve/" + hub_sha + "/" + path)
            if hub_sha
            else None
        )
        if remote is None and not hub_sha:
            _result(checks, label + "_pinned_hub_read", False, "immutable Hub SHA unavailable")
        if label == "app":
            hub_app = remote
            if local is not None:
                canonical_app_sha = sha256(local)
        else:
            hub_frontend = remote
        _result(
            checks, label + "_parity",
            local is not None and remote is not None and local == remote,
            "exact canonical GitHub checkout vs immutable Hub bytes; local="
            + (sha256(local) if local is not None else "UNAVAILABLE")
            + " Hub=" + (sha256(remote) if remote is not None else "UNAVAILABLE"),
        )

    review_path = "static/public-review.json"
    try:
        raw_review = (root / review_path).read_bytes()
    except OSError:
        raw_review = None
    pinned_review = (safe_read("review_pinned_hub_read", SPACE_HUB + "/resolve/" + hub_sha + "/" + review_path)
                     if hub_sha else None)
    _result(checks, "review_source_parity", bool(raw_review) and raw_review == pinned_review,
            "immutable review artifact must equal checkout bytes")

    page = safe_read("live_frontend_read", LIVE_URL + "/")
    _result(
        checks, "served_frontend_parity",
        page is not None and hub_frontend is not None and page == hub_frontend,
        "actual HTTP-served HTML must equal the immutable Space source",
    )
    _result(
        checks, "served_javascript_syntax",
        page is not None and js_valid(page),
        "actual served inline JavaScript must parse under Node --check",
    )

    links = _ViewerLinks()
    try:
        links.feed((page or b"").decode("utf-8"))
        links.close()
    except (UnicodeError, ValueError, AssertionError):
        links = _ViewerLinks()
    for suffix, mime in VIEWER.items():
        name = "viewer_" + suffix
        filename = "szl-space-hologram." + suffix
        _result(checks, name + "_linked", links.linked(suffix),
                "one local viewer reference required without a base override")
        try:
            source = (root / "static" / filename).read_bytes()
        except OSError:
            source = None
        pinned = (safe_read(name + "_pinned_hub_read",
                            SPACE_HUB + "/resolve/" + hub_sha + "/static/" + filename)
                  if hub_sha else None)
        _result(checks, name + "_source_parity", bool(source) and pinned == source,
                "nonempty checkout bytes must match the immutable Space source")
        try:
            body, headers = read(LIVE_URL + "/" + filename)
            served_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            _result(checks, name + "_served", bool(source) and body == source and served_type == mime,
                    "expected " + mime + " and checkout bytes, served sha256=" + sha256(body))
        except Exception as exc:
            _result(checks, name + "_served", False,
                    "live asset unavailable (" + type(exc).__name__ + ")")

    expected_version = None
    if hub_app is not None:
        match = re.search(rb'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', hub_app, re.M)
        if match:
            expected_version = match.group(1).decode("ascii", errors="replace")

    for endpoint in ENDPOINTS:
        name = "api_" + endpoint
        try:
            body, headers = read(LIVE_URL + "/api/" + endpoint)
            doc = parse_envelope(body, headers)
            fresh = timestamp_fresh(doc.get("ts"), now=now)
            _result(checks, name + "_hash_envelope", True, "HTTP 200, matching body SHA-256, OK envelope")
            _result(checks, name + "_freshness", fresh, "server timestamp within 15 minutes (with 120s clock skew)")
            data = doc["data"]
            if endpoint == "health":
                ok = expected_version is not None and data.get("version") == expected_version
                _result(checks, "health_version_parity", ok, "API health version must match pinned Space source")
                # Exact equality to the checkout's hexdigest also requires 64 lowercase hex digits.
                _result(checks, "health_self_sha256_parity",
                        canonical_app_sha is not None and data.get("self_sha256") == canonical_app_sha,
                        "API health self_sha256 must match exact canonical GitHub app.py bytes")
            elif endpoint == "mesh":
                _result(checks, "review_projection_parity",
                        review_matches(data.get("public_review"), raw_review),
                        "served review must match the checkout claims, source lines, votes and date")
            elif endpoint == "fleet":
                _result(checks, "fleet_live_provenance", *fleet_evidence(data, now=now))
            elif endpoint == "hf":
                _result(
                    checks, "hf_inventory_live",
                    data.get("source") == "live",
                    "HF inventory live readback required",
                )
            elif endpoint == "estate":
                gh = data.get("github")
                _result(
                    checks, "github_census_live",
                    isinstance(gh, dict) and gh.get("source") == "live",
                    "GitHub census must come from live public API, not a fixed snapshot",
                )
        except Exception as e:
            _result(checks, name + "_hash_envelope", False, "API unavailable or unverified (" + type(e).__name__ + ")")
            _result(checks, name + "_freshness", False, "cannot prove server timestamp freshness")
            required = {"health": "health_version_parity", "fleet": "fleet_live_provenance",
                        "hf": "hf_inventory_live", "estate": "github_census_live",
                        "mesh": "review_projection_parity"}
            if endpoint in required:
                _result(checks, required[endpoint], False, "API unavailable")
            if endpoint == "health":
                _result(checks, "health_self_sha256_parity", False, "verified health envelope unavailable")
    hold = [name for name, entry in checks.items() if entry["result"] != "PASS"]
    return {
        "schema": "szl.frontier-console.live-admission/v1",
        "checked_at_utc": checked_at,
        "scope": "public GitHub/HF source parity, browser syntax, response integrity, source freshness",
        "admission": "HOLD" if hold else "PASS_FOR_SCOPED_CHECKS_ONLY",
        "hub_revision": hub_sha,
        "hold_checks": hold,
        "checks": checks,
        "limitations": [
            "Unsigned HTTP response digests do not prove cryptographic model provenance.",
            "Historical mesh snapshots do not prove current model evaluation, signing, or training.",
            "The check never authorizes promotion, spending, GPU training, DNS, or secret use.",
            "Reported running counts do not establish application readiness or unreported capacity.",
        ],
    }


def main() -> int:
    report = assess()
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report["admission"] == "PASS_FOR_SCOPED_CHECKS_ONLY" else 1


if __name__ == "__main__":
    sys.exit(main())
