from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from tile_job_server import Queue, execute_one, menu, prepared_previews
import manager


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


class MenuTest(unittest.TestCase):
    def test_server_actions_and_ready_preview(self):
        with tempfile.TemporaryDirectory() as root:
            m = SimpleNamespace(root=Path(root))
            path = m.root / "work" / "belaya-lazy.ready"
            manifest = path/"http/river-tiles/belaya-before/manifest.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text('{}')
            (path/"http/current.json").write_text('{"release":"belaya-before"}')
            (path/"index").mkdir()
            (path/"index/belaya-before.gpkg").touch()
            (m.root/"work/belaya-lazy.partial").mkdir()
            self.assertEqual(prepared_previews(m), [path])
            with redirect_stdout(StringIO()), patch("tile_job_server.dispatch") as dispatch, patch(
                    "builtins.input", side_effect=["1","2","","3","5","6","4","0"]):
                menu(m)
            args = [call.args[1] for call in dispatch.call_args_list]
            self.assertEqual([a.server_action for a in args],
                             ["status","start","start","submit","submit","stop"])
            self.assertEqual(args[1].preview, path)
            self.assertIsNone(args[2].preview)
            self.assertEqual([args[3].job,args[4].job], ["rivers","relief"])

    def test_main_menu_opens_server_menu(self):
        with redirect_stdout(StringIO()) as out, patch("tile_job_server.menu") as submenu, patch(
                "builtins.input", side_effect=["11","0"]):
            stub = SimpleNamespace(status=None, doctor=None, publish_relief=None)
            manager.menu(stub)
        self.assertIn("11. Сервер обработки и тайлов", out.getvalue())
        submenu.assert_called_once_with(stub)


if __name__ == "__main__":
    unittest.main()
