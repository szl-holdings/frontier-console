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


if __name__ == "__main__":
    unittest.main()
