"""Offline release admission invariants: no network, credentials, or deployments."""
import hashlib
import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.review_contract import projection

REVIEW_FILE = "static/public-review.json"
RAW_REVIEW = (Path(__file__).resolve().parents[1] / REVIEW_FILE).read_bytes()

MODULE = Path(__file__).resolve().parents[1] / "tools" / "live_admission.py"
spec = importlib.util.spec_from_file_location("szl_live_admission", MODULE)
admission = importlib.util.module_from_spec(spec)
spec.loader.exec_module(admission)
NOW = datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc)
SHA = "a" * 40


def api_response(data, *, ts="2026-11-19T16:00:00Z"):
    body = json.dumps({"status": "OK", "ts": ts, "data": data}, sort_keys=True).encode()
    return body, {"x-szl-receipt": "sha256:" + hashlib.sha256(body).hexdigest()}


VIEWER = {"css": (b"body{}", "text/css"), "js": (b"void 0", "text/javascript")}


def fixture(fleet_source="live"):
    local_app = b'APP_VERSION = "1.3.1"\n'
    local_html = (b'<html><link rel="stylesheet" href="./szl-space-hologram.css">'
                  b'<script src="./szl-space-hologram.js" defer></script>'
                  b'<script>const message="healthy";</script></html>\n')
    urls = {
        admission.SPACE_HUB + "/resolve/" + SHA + "/" + REVIEW_FILE: (RAW_REVIEW, {}),
        admission.SPACE_API: (json.dumps({
            "sha": SHA, "runtime": {"stage": "RUNNING", "sha": SHA}
        }).encode(), {}),
        admission.SPACE_HUB + "/resolve/" + SHA + "/app.py": (local_app, {}),
        admission.SPACE_HUB + "/resolve/" + SHA + "/static/index.html": (local_html, {}),
        admission.LIVE_URL + "/": (local_html, {}),
    }
    for ext, (data, mime) in VIEWER.items():
        name = "szl-space-hologram." + ext
        urls[admission.SPACE_HUB + "/resolve/" + SHA + "/static/" + name] = (data, {})
        urls[admission.LIVE_URL + "/" + name] = (data, {"content-type": mime + "; charset=utf-8"})
    for ep in admission.ENDPOINTS:
        data = {"source": "live"}
        if ep == "mesh":
            data = {"public_review": projection(RAW_REVIEW)}
        if ep == "health":
            data = {"version": "1.3.1", "self_sha256": hashlib.sha256(local_app).hexdigest()}
        if ep == "estate":
            data = {"github": {"source": "live"}}
        if ep == "fleet":
            data = {
                "source": fleet_source, "ts": "2026-11-19T15:58:00Z",
                "total_lanes": 2, "parked_count": 1,
                "active": [{"lane": "demo-1", "replicas": 1, "instances": 1}],
                "coverage": {"metric": "running_count", "state": "COMPLETE", "observed": 1, "requested": 1},
            }
        urls[admission.LIVE_URL + "/api/" + ep] = api_response(data)
    return local_app, local_html, urls


class EnvelopeTests(unittest.TestCase):
    def test_valid_receipt(self):
        body, headers = api_response({"version": "1.3.1"})
        self.assertEqual(admission.parse_envelope(body, headers)["data"]["version"], "1.3.1")

    def test_tampered_body_rejected(self):
        body, headers = api_response({"version": "1.3.1"})
        with self.assertRaisesRegex(ValueError, "mismatch"):
            admission.parse_envelope(body.replace(b"1.3.1", b"1.3.2"), headers)

    def test_missing_hash_rejected(self):
        body, _ = api_response({})
        with self.assertRaisesRegex(ValueError, "missing"):
            admission.parse_envelope(body, {})

    def test_non_ok_envelope_rejected_even_with_valid_hash(self):
        body = b'{"status":"UNAVAILABLE","data":{}}'
        header = {"x-szl-receipt": "sha256:" + admission.sha256(body)}
        with self.assertRaisesRegex(ValueError, "not an OK"):
            admission.parse_envelope(body, header)

    def test_fresh_timestamp_limits(self):
        self.assertTrue(admission.timestamp_fresh("2026-11-19T15:46:00Z", now=NOW))
        self.assertFalse(admission.timestamp_fresh("2026-11-19T15:44:00Z", now=NOW))
        self.assertFalse(admission.timestamp_fresh("2026-11-19T16:03:00Z", now=NOW))
        self.assertFalse(admission.timestamp_fresh("INVALID", now=NOW))

    def test_static_js_parse_guard(self):
        self.assertTrue(admission.script_syntax_ok(b"<script>const x=1;</script>"))
        self.assertFalse(admission.script_syntax_ok(b"<script>const x=(;</script>"))
        self.assertFalse(admission.script_syntax_ok(b"<div>No script</div>"))
        # External asset tags are skipped, while classic inline blocks share
        # one browser lexical scope and are checked together.
        self.assertTrue(
            admission.script_syntax_ok(
                b'<script>const x=1;</script><script src="./szl-space-hologram.js" defer></script>'
            )
        )
        self.assertFalse(
            admission.script_syntax_ok(
                b"<script>const x=1;</script><script>const x=2;</script>"
            )
        )
        self.assertFalse(
            admission.script_syntax_ok(
                b"<script>const x=1;</script><script>const y=(;</script>"
            )
        )
        self.assertTrue(
            admission.script_syntax_ok(
                b'<script type="application/ld+json">{"@context":"https://schema.org"}</script>'
                b"<script>const x=1;</script>"
            )
        )
        self.assertFalse(
            admission.script_syntax_ok(
                b'<script type="application/ld+json">{"@context":"https://schema.org"}</script>'
            )
        )
        self.assertFalse(
            admission.script_syntax_ok(b'<script src="./a.js" defer></script>')
        )
        self.assertFalse(
            admission.script_syntax_ok(
                b"<script>var x=1;</script>" * (admission.MAX_SCRIPT_BLOCKS + 1)
            )
        )


class AdmissionTests(unittest.TestCase):
    def run_fixture(self, *, fleet="live", alter=None, missing=None, missing_local_app=False):
        app, html, urls = fixture(fleet)
        if alter:
            alter(urls)
        with tempfile.TemporaryDirectory(prefix="szl-admission-tests-") as d:
            root = Path(d)
            (root / "static").mkdir()
            (root / REVIEW_FILE).write_bytes(RAW_REVIEW)
            if not missing_local_app:
                (root / "app.py").write_bytes(app)
            (root / "static" / "index.html").write_bytes(html)

            for ext, (data, _) in VIEWER.items():
                (root / "static" / ("szl-space-hologram." + ext)).write_bytes(data)

            def read(url):
                if url == missing:
                    raise TimeoutError("offline")
                return urls[url]

            return admission.assess(root=root, read=read, now=NOW)

    def test_unavailable_or_rewritten_review_holds_even_with_new_body_checksum(self):
        key = admission.LIVE_URL + "/api/mesh"
        for change in (
            lambda r: r.update(state="UNAVAILABLE"),
            lambda r: r.update(reviewed_utc="2000-01-01T00:00:00Z"),
            lambda r: r["claims"][0].update(kimi="UNPROVEN"),
            lambda r: r["claims"][1].update(start=True),
            lambda r: r["claims"][0].update(claim="Substitution"),
            lambda r: r["claims"][1].update(commit="a" * 40),
            lambda r: r["claims"].reverse(),
            lambda r: r.clear(),
        ):
            def alter(urls):
                review = projection(RAW_REVIEW)
                change(review)
                urls[key] = api_response({"public_review": review})
            self.assertEqual(self.run_fixture(alter=alter)["hold_checks"], ["review_projection_parity"])
        self.assertIn("review_projection_parity", self.run_fixture(missing=key)["hold_checks"])

    def test_pinned_review_file_drift_holds_even_with_correct_api(self):
        def alter(urls):
            urls[admission.SPACE_HUB + "/resolve/" + SHA + "/" + REVIEW_FILE] = (b"{}", {})
        self.assertEqual(self.run_fixture(alter=alter)["hold_checks"], ["review_source_parity"])

    def test_all_scoped_obligations_pass(self):
        result = self.run_fixture()
        self.assertEqual(result["admission"], "PASS_FOR_SCOPED_CHECKS_ONLY")
        self.assertEqual(result["hold_checks"], [])
        self.assertEqual(result["checks"]["health_self_sha256_parity"]["result"], "PASS")
        self.assertIn("Historical mesh snapshots", result["limitations"][1])

    def test_fresh_fleet_envelope_does_not_override_missing_or_inconsistent_counts(self):
        key = admission.LIVE_URL + "/api/fleet"
        for changes in [
            {"ts": "2026-11-19T15:44:59Z"}, {"ts": "2026-11-19T16:02:01Z"}, {"ts": None},
            {"total_lanes": 0}, {"parked_count": True}, {"coverage": {}},
            {"coverage": {"metric": "running_count", "state": "COMPLETE", "observed": True, "requested": 1}},
            {"active": [], "total_lanes": 1,
             "coverage": {"metric": "running_count", "state": "NO_DEMAND", "observed": 0, "requested": 0}},
            *[{"active": [{"lane": "demo-1", "replicas": 1, "instances": value}]}
              for value in [True, 0, 2, "UNKNOWN", None, -1, "1"]],
            {"active": [{"lane": "demo-1", "replicas": 1, "instances": 1}] * 2, "total_lanes": 3,
             "coverage": {"metric": "running_count", "state": "COMPLETE", "observed": 2, "requested": 2}},
        ]:
            with self.subTest(changes=changes):
                def alter(urls):
                    data = json.loads(urls[key][0])["data"]
                    urls[key] = api_response({**data, **changes})
                self.assertEqual(self.run_fixture(alter=alter)["hold_checks"], ["fleet_live_provenance"])

    def test_viewer_live_failures_override_healthy_html_and_api(self):
        for ext, (body, mime) in VIEWER.items():
            live = admission.LIVE_URL + "/szl-space-hologram." + ext
            key = "viewer_" + ext + "_served"
            self.assertEqual(self.run_fixture(missing=live)["hold_checks"], [key])
            for data, kind in ((body, "text/html"), (b"<html>oops", mime), (b"", mime),
                               (body + b" ", mime), (body, "")):
                with self.subTest(ext=ext, data=data, kind=kind):
                    def change(urls):
                        urls[live] = (data, {"content-type": kind})
                    self.assertEqual(self.run_fixture(alter=change)["hold_checks"], [key])

    def test_correct_live_bytes_cannot_mask_stale_hub_assets(self):
        for ext in VIEWER:
            def change(urls):
                path = "/static/szl-space-hologram." + ext
                urls[admission.SPACE_HUB + "/resolve/" + SHA + path] = (b"old", {})
            result = self.run_fixture(alter=change)
            self.assertEqual(result["hold_checks"], ["viewer_" + ext + "_source_parity"])

    def test_live_refs_cannot_be_missing_duplicated_or_redirected_by_base(self):
        for html in (b"", b'<!-- <script src="/szl-space-hologram.js"></script> -->',
                     b'<script src="/szl-space-hologram.js"></script>' * 2,
                     b'<base href="https://example.org/"><script src="/szl-space-hologram.js"></script>'):
            def change(urls):
                urls[admission.LIVE_URL + "/"] = (html, {})
            self.assertIn("viewer_js_linked", self.run_fixture(alter=change)["hold_checks"])

    def test_live_redirect_rejected_before_following(self):
        with self.assertRaisesRegex(ValueError, "redirected"):
            admission._NoLiveRedirect().redirect_request(None, None, 302, "", {}, "https://example.org")

    def test_same_version_and_valid_envelope_do_not_substitute_for_checkout_digest(self):
        for fields in ({}, {"self_sha256": "0" * 64}, {"self_sha256": "a" * 63},
                       {"self_sha256": "g" * 64}, {"self_sha256": None}, {"self_sha256": 0}):
            with self.subTest(fields=fields):
                def mutate(urls):
                    urls[admission.LIVE_URL + "/api/health"] = api_response({"version": "1.3.1", **fields})
                result = self.run_fixture(alter=mutate)
                self.assertEqual(result["hold_checks"], ["health_self_sha256_parity"])
                self.assertEqual(result["admission"], "HOLD")

    def test_health_digest_is_bound_to_checkout_not_hub(self):
        def mutate(urls):
            other = b'APP_VERSION = "1.3.1"\n# different backend bytes\n'
            urls[admission.SPACE_HUB + "/resolve/" + SHA + "/app.py"] = (other, {})
            urls[admission.LIVE_URL + "/api/health"] = api_response(
                {"version": "1.3.1", "self_sha256": hashlib.sha256(other).hexdigest()})
        result = self.run_fixture(alter=mutate)
        self.assertEqual(set(result["hold_checks"]), {"app_parity", "health_self_sha256_parity"})

    def test_missing_checkout_is_not_a_matching_missing_digest(self):
        def mutate(urls):
            urls[admission.LIVE_URL + "/api/health"] = api_response({"version": "1.3.1"})
        result = self.run_fixture(alter=mutate, missing_local_app=True)
        self.assertIn("health_self_sha256_parity", result["hold_checks"])

    def test_runtime_revision_mismatch_or_unknown_is_hold(self):
        for reported in ("b" * 40, "", None, "A" * 40):
            with self.subTest(reported=reported):
                def mutate(urls):
                    meta = json.loads(urls[admission.SPACE_API][0])
                    meta["runtime"]["sha"] = reported
                    urls[admission.SPACE_API] = (json.dumps(meta).encode(), {})
                result = self.run_fixture(alter=mutate)
                self.assertEqual(result["admission"], "HOLD")
                self.assertEqual(result["hold_checks"], ["runtime_revision_parity"])

    def test_malformed_runtime_is_explicit_hold(self):
        def mutate(urls):
            meta = json.loads(urls[admission.SPACE_API][0])
            meta["runtime"] = "broken"
            urls[admission.SPACE_API] = (json.dumps(meta).encode(), {})
        result = self.run_fixture(alter=mutate)
        self.assertEqual(set(result["hold_checks"]), {"runtime_revision_parity", "space_stage"})

    def test_fleet_snapshot_prevents_false_green(self):
        result = self.run_fixture(fleet="SNAPSHOT (SALAD_API_KEY not configured)")
        self.assertEqual(result["admission"], "HOLD")
        self.assertIn("fleet_live_provenance", result["hold_checks"])

    def test_served_js_parse_failure_prevents_false_green(self):
        def mutate(urls):
            invalid = b"<html><script>const x=(;</script></html>"
            urls[admission.LIVE_URL + "/"] = (invalid, {})
            urls[admission.SPACE_HUB + "/resolve/" + SHA + "/static/index.html"] = (invalid, {})
        result = self.run_fixture(alter=mutate)
        self.assertIn("served_javascript_syntax", result["hold_checks"])
        self.assertIn("served_frontend_parity", result["checks"])
        self.assertEqual(result["admission"], "HOLD")

    def test_missing_hub_revision_fails_closed(self):
        result = self.run_fixture(missing=admission.SPACE_API)
        self.assertEqual(result["admission"], "HOLD")
        self.assertIn("hub_revision", result["hold_checks"])
        self.assertIn("app_parity", result["hold_checks"])

    def test_unauthenticated_api_failure_fails_closed(self):
        result = self.run_fixture(missing=admission.LIVE_URL + "/api/health")
        self.assertEqual(result["admission"], "HOLD")
        self.assertIn("api_health_hash_envelope", result["hold_checks"])
        self.assertIn("health_version_parity", result["hold_checks"])
        self.assertIn("health_self_sha256_parity", result["hold_checks"])

    def test_stale_api_receipt_timestamp_is_not_current_health(self):
        def mutate(urls):
            key = admission.LIVE_URL + "/api/health"
            data = json.loads(urls[key][0])["data"]
            urls[key] = api_response(data, ts="2026-11-19T15:30:00Z")
        result = self.run_fixture(alter=mutate)
        self.assertEqual(result["admission"], "HOLD")
        self.assertEqual(result["hold_checks"], ["api_health_freshness"])


if __name__ == "__main__":
    unittest.main()
