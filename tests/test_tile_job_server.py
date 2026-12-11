from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from tile_job_server import Queue, execute_one


class Deferred(RuntimeError):
    pass


class QueueTest(unittest.TestCase):
    def test_persistent_wait_complete_and_recover(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root) / "tasks.sqlite3"
            q = Queue(db)
            self.assertEqual(q.submit("rivers", False), (1, True))
            self.assertEqual(q.submit("rivers", False), (1, False))
            self.assertEqual(q.submit("relief", True), (2, True))
            q = Queue(db)

            def launch(job, force, wait):
                self.assertTrue(wait)
                if job == "rivers":
                    raise Deferred("Garmin")
                self.assertTrue(force)

            self.assertTrue(execute_one(q, launch, Deferred))
            self.assertTrue(execute_one(q, launch, Deferred))
            states = {row["id"]: row["state"] for row in q.recent()}
            self.assertEqual(states, {1: "waiting", 2: "complete"})
            self.assertFalse(execute_one(q, launch, Deferred))
            q.finish(1, "queued")
            self.assertEqual(q.claim()["id"], 1)
            q.recover()
            self.assertEqual(q.submit("rivers", False), (3, True))

            def fail(*args, **kwargs):
                raise subprocess.CalledProcessError(75, "worker")

            execute_one(q, fail, Deferred)
            self.assertEqual(q.recent()[0]["state"], "waiting")


if __name__ == "__main__":
    unittest.main()
