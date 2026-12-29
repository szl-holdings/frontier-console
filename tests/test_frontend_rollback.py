import inspect
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import rehearse_frontend_rollback as rehearsal


class FrontendRollbackTests(unittest.TestCase):
    def test_requires_an_immutable_commit(self):
        with self.assertRaisesRegex(ValueError, "full, immutable"):
            rehearsal.source_files("main")

    def test_identical_frontends_cannot_stand_in_for_a_rollback(self):
        source = {"static/index.html": b"one"}
        with patch.object(rehearsal, "source_files", return_value=source):
            with self.assertRaisesRegex(ValueError, "isolated static/index.html"):
                rehearsal.rehearse("previous", "candidate")

    def test_rejects_an_unrehearsed_runtime_or_dependency_change(self):
        for name in ("app.py", "Dockerfile", "requirements.lock", "static/runtime.js"):
            with self.subTest(path=name):
                before = {"static/index.html": b"before", name: b"one"}
                after = {"static/index.html": b"after", name: b"two"}
                with patch.object(rehearsal, "source_files", side_effect=[before, after]):
                    with self.assertRaisesRegex(ValueError, "isolated static/index.html"):
                        rehearsal.rehearse("previous", "candidate")

    def test_paired_rehearsal_requires_both_files_and_an_unchanged_review_and_lock(self):
        before = {"app.py": b"old", "static/index.html": b"old", "static/public-review.json": b"fixed",
                  "requirements.lock": b"fixed"}
        after = {**before, "app.py": b"new", "static/index.html": b"new"}
        for name in before:
            with self.subTest(name=name):
                invalid = {**after, name: b"old" if before[name] == b"old" else b"changed"}
                with patch.object(rehearsal, "source_files", side_effect=[before, invalid]):
                    with self.assertRaisesRegex(ValueError, "paired rehearsal"):
                        rehearsal.rehearse("previous", "candidate", with_app=True)
        with patch.object(rehearsal, "source_files", side_effect=[before, after]), \
                patch.object(rehearsal, "measure", side_effect=lambda *args: {"port": 4444}) as measure:
            report = rehearsal.rehearse("previous", "candidate", with_app=True)
        self.assertEqual([item["phase"] for item in report["phases"]], ["baseline", "candidate", "restored"])
        self.assertEqual([args.args[-1] for args in measure.call_args_list],
                         [rehearsal.digest(b) for b in (b"new", b"old", b"new")])
        self.assertEqual(set(report["locked_inputs_sha256"]), {"requirements.lock", "static/public-review.json"})

    def test_phase_passes_review_hash_across_the_subprocess_boundary(self):
        raw = (rehearsal.ROOT / "static/public-review.json").read_bytes()
        files = {"app.py": b"app", "static/index.html": b"page", "static/public-review.json": raw}
        with TemporaryDirectory() as scratch, patch.object(rehearsal.subprocess, "check_output", return_value=b"{}") as run:
            rehearsal.measure(rehearsal.Path(scratch), 123, files, "a" * 64, "b" * 64)
        args = json.loads(run.call_args.kwargs["input"])
        bound = inspect.signature(rehearsal.probe_phase).bind(*args)
        self.assertEqual(bound.arguments["review_hash"],
                         rehearsal.digest(json.dumps(rehearsal.projection(raw), sort_keys=True).encode()))
        self.assertEqual(bound.arguments["wrong_app"], "b" * 64)
        self.assertIsNone(rehearsal.expected_review({}))
        with self.assertRaises(ValueError):
            rehearsal.expected_review({"static/public-review.json": b"{}"})


if __name__ == "__main__":
    unittest.main()
