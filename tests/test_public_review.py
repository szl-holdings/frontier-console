import hashlib
import io
import json
import unittest
from unittest.mock import patch

from test_receipt_contract import load_app
from tools import review_public_sources as review
from tools.review_contract import browser_pin, projection, review_matches
from pathlib import Path


app = load_app()


class PublicReviewTests(unittest.TestCase):
    def test_served_projection(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            response = app.mesh()
        self.assertEqual(response.headers["X-SZL-Receipt"],
                         "sha256:" + hashlib.sha256(response.body).hexdigest())
        data = json.loads(response.body)["data"]["public_review"]
        self.assertEqual(data["state"], "SNAPSHOT")
        self.assertEqual(len(data["claims"]), 3)
        with open(app.REVIEW_PATH, "rb") as f:
            original = json.load(f)
        self.assertEqual(original["sources"], review.SOURCES)
        self.assertEqual([r["catalog_sha256"] for r in original["reviewers"]],
                         list(review.MODELS.values()))
        for claim in data["claims"]:
            for i, key in enumerate(("kimi", "nemotron")):
                self.assertEqual(claim[key], original["reviewers"][i]["votes"][claim["repo"]])
        self.assertFalse(json.loads(app.readyz().body)["data"]["productionAuthorization"])

    def test_source_pins_and_browser_agree(self):
        raw = Path(app.REVIEW_PATH).read_bytes()
        actual = app.public_review()
        self.assertTrue(review_matches(actual, raw))
        self.assertEqual(projection(raw), actual)
        html = Path(app.REVIEW_PATH).with_name("index.html").read_text(encoding="utf-8")
        self.assertIn('const REVIEW_PIN="' + browser_pin(actual) + '";', html)
        self.assertEqual(json.loads(app.readyz().body)["data"]["reviewStatus"], "SNAPSHOT")

    def test_invalid_source_fails_even_after_repin(self):
        for invalid in ({"start": True}, {"end": 0}, {"commit": "a" * 64},
                        {"path": "unrelated.md"}, {"claim": "  "}):
            report = json.loads(Path(app.REVIEW_PATH).read_bytes())
            report["sources"][0].update(invalid)
            raw = json.dumps(report).encode()
            self.assertFalse(review_matches(app.public_review(), raw))
            with patch.object(app, "REVIEW_SHA256", hashlib.sha256(raw).hexdigest()), \
                    patch.object(app.io, "open", return_value=io.BytesIO(raw)):
                self.assertEqual(json.loads(app.readyz().body)["data"]["reviewStatus"], "UNAVAILABLE")

    def test_review_metadata(self):
        with open(app.REVIEW_PATH, "rb") as f:
            report = json.load(f)
        report["reviewed_utc"] = "2026-01-01T00:00:00Z"
        midnight = 1767225600
        self.assertTrue(app.valid_review_header(report, midnight - 120))
        self.assertFalse(app.valid_review_header(report, midnight - 121))
        self.assertTrue(app.valid_review_header(report, midnight + 86400))
        for bad in ({"schema": True}, {"reviewed_utc": "2026-02-30T00:00:00Z"},
                    {"input_sha256": "a" * 64 + "\n"}, {"reviewers": []}):
            self.assertFalse(app.valid_review_header({**report, **bad}, midnight))
        report["reviewers"][0]["catalog_sha256"] = "x" * 64
        self.assertFalse(app.valid_review_header(report, midnight))

    def test_missing_and_modified(self):
        for raw in (b"{}", b"x" * 17000):
            with patch.object(app.io, "open", return_value=io.BytesIO(raw)):
                self.assertEqual(app.public_review(), {"state": "UNAVAILABLE", "claims": []})
        with patch.object(app.io, "open", side_effect=FileNotFoundError):
            self.assertEqual(app.public_review()["state"], "UNAVAILABLE")

    def test_bad_pinned_payloads(self):
        for variant in ("incomplete", "same_model", "mismatch", "unknown"):
            with open(app.REVIEW_PATH, "rb") as f:
                report = json.load(f)
            rows = report["reviewers"]
            if variant == "incomplete":
                rows.pop()
            elif variant == "same_model":
                rows[1] = rows[0]
            elif variant == "mismatch":
                rows[0]["returned"] = rows[1]["returned"]
            else:
                rows[0]["votes"]["a11oy"] = "GO"
            raw = json.dumps(report).encode()
            with patch.object(app, "REVIEW_SHA256", hashlib.sha256(raw).hexdigest()), \
                    patch.object(app.io, "open", return_value=io.BytesIO(raw)):
                self.assertEqual(app.public_review()["state"], "UNAVAILABLE")

    def test_invalid_responses(self):
        tag = next(iter(review.MODELS))
        votes = {row["repo"]: "SUPPORTED" for row in review.SOURCES}
        msg = {"role": "assistant", "content": json.dumps(votes)}
        ok = {"done": True, "done_reason": "stop", "model": tag, "message": msg}
        self.assertEqual(review.verdict(tag, ok), votes)
        for bad in ({"done": False}, {"done_reason": "length"}, {"model": "other"},
                    {"message": dict(msg, tool_calls=[{}])},
                    {"message": dict(msg, content='{"a11oy":"X","a11oy":"GO"}')},
                    {"message": dict(msg, content="{}")}):
            with self.assertRaises(ValueError):
                review.verdict(tag, {**ok, **bad})

    def test_inventory_drift_stops_before_chat(self):
        inventory = {"models": [
            {"name": tag, "remote_host": "https://ollama.com", "digest": pin,
             "remote_model": tag.removesuffix(":cloud")} for tag, pin in review.MODELS.items()
        ]}
        inventory["models"][1]["digest"] = "0" * 64
        with patch.object(review, "request", return_value=json.dumps(inventory)) as req:
            with self.assertRaises(ValueError):
                review.review()
            req.assert_called_once_with(review.BASE + "tags")

    def test_source_drift(self):
        with patch.object(review, "request", return_value=b"new source"):
            with self.assertRaisesRegex(ValueError, "source drift"):
                review.prepare()
