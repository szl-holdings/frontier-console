"""Exercise the provider adapter and exact response bytes without credentials."""
import hashlib
import io
import json
import threading
import unittest
from unittest.mock import patch

from test_receipt_contract import load_app


def group(i, replicas=1, running=1):
    return {
        "name": f"worker-{i}", "replicas": replicas,
        "current_state": {"instance_status_counts": {"running_count": running}},
        "container": {"private": "do-not-echo"},
    }


class FleetTests(unittest.TestCase):
    def setUp(self):
        self.app = load_app()

    def probe(self, body):
        with patch.dict(self.app.os.environ, {"SALAD_API_KEY": "fixture"}), patch.object(
            self.app.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(body).encode())
        ) as read:
            result = self.app._salad_fleet()
        read.assert_called_once()
        self.assertNotIn("do-not-echo", json.dumps(result))
        return result

    def test_over_25_groups_uses_one_listing_and_preserves_unknowns(self):
        rows = [group(i) for i in range(30)]
        for row in rows[25:]:
            row.pop("current_state")
        data = self.probe({"items": rows + [group(30, replicas=0)]})
        self.assertEqual(data["coverage"], {
            "metric": "running_count", "requested": 30, "observed": 25, "state": "PARTIAL",
        })
        self.assertEqual(data["active"][-1]["instances"], "UNKNOWN")
        self.assertEqual((data["parked_count"], data["total_lanes"]), (1, 31))
        rows[29] = group(29)
        self.assertEqual(self.probe(rows)["active"][29]["instances"], 1)

    def test_zero_running_is_a_real_measurement_and_zero_target_is_excluded(self):
        data = self.probe({"containers": [group(1, running=0), group(2, replicas=0)]})
        self.assertEqual(data["coverage"]["state"], "COMPLETE")
        self.assertEqual(data["active"], [{"lane": "worker-1", "replicas": 1, "instances": 0}])
        for groups in [[], [group(0, replicas=0)]]:
            self.assertEqual(self.probe({"items": groups})["coverage"]["state"], "NO_DEMAND")

    def test_malformed_detail_is_never_counted_as_instances(self):
        for bad in [True, "1", -1, 2.5, {}, None, 2**31]:
            with self.subTest(bad=bad):
                data = self.probe([group(0, running=bad)])
                self.assertEqual(data["active"][0]["instances"], "UNKNOWN")
                self.assertEqual(data["coverage"]["observed"], 0)

    def test_incomplete_or_ambiguous_inventory_cannot_imply_parked_capacity(self):
        for bad in [{}, None, {"items": {}, "containers": []}, {"items": [], "total": 2},
                    {"items": [], "has_more": True}, [None], [group(0), group(0)], [{"name": "demo"}],
                    [group(0, replicas=False)], [group(0, replicas=-1)], [group("../private")]]:
            with self.subTest(bad=bad):
                result = self.probe(bad)
                self.assertIn("DEGRADED", result["source"])
                self.assertNotIn("parked_count", result)
                self.assertNotIn("error", result)

    def test_cache_hit_reissues_checksum_without_rewriting_provider_time(self):
        stamps = ["2026-12-28T10:00:00Z", "2026-12-28T10:00:01Z", "2026-12-28T10:04:59Z"]
        with patch.dict(self.app.os.environ, {"SALAD_API_KEY": "fixture"}), patch.object(
            self.app.urllib.request, "urlopen", return_value=io.BytesIO(b'{"items":[]}')
        ) as read, patch.object(self.app, "_now", side_effect=stamps):
            first, second = self.app.fleet(), self.app.fleet()
        read.assert_called_once()
        self.assertNotEqual(first.body, second.body)
        for response in (first, second):
            self.assertEqual(json.loads(response.body)["data"]["ts"], stamps[0])
            self.assertEqual(response.headers["X-SZL-Receipt"], "sha256:" + hashlib.sha256(response.body).hexdigest())

    def test_fleet_cache_concurrency(self):
        # Hold the first probe until all eight requests reach the lock.
        count_lock = threading.Lock()
        all_arrived = threading.Event()
        lock = threading.Lock()
        arrivals = 0
        observation = self.app._fleet_observation([group(0)], "2026-12-28T10:00:00Z")
        results = [None] * 8
        errors = []

        class TrackedLock:
            def __enter__(self):
                nonlocal arrivals
                with count_lock:
                    arrivals += 1
                    if arrivals == len(results):
                        all_arrived.set()
                if not lock.acquire(timeout=5):
                    raise TimeoutError("fleet lock")

            def __exit__(self, *args):
                lock.release()

        def probe():
            if not all_arrived.wait(3):
                raise TimeoutError("concurrent requests did not arrive")
            return observation

        def worker(i):
            try:
                results[i] = json.loads(self.app.fleet().body)["data"]
            except Exception as exc:
                errors.append(exc)

        with patch.object(self.app, "_FLEET_LOCK", TrackedLock()), patch.object(
            self.app, "_salad_fleet", side_effect=probe
        ) as read:
            threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(6)
            self.assertFalse(any(thread.is_alive() for thread in threads))
            read.assert_called_once()
        self.assertEqual(errors, [])
        self.assertEqual(results, [observation] * 8)
