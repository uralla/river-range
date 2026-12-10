"""Integration: manager captures actual child output and records successful and failed runs."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
FIXTURE = """
from contextlib import nullcontext
import subprocess, sys
from unittest.mock import patch
from pathlib import Path
import manager

m = manager.Manager(Path(sys.argv[1]))
code = sys.argv[2]

def build(*args, **kwargs):
    print("этап в Python", flush=True)
    subprocess.run([sys.executable, "-c",
        'import sys; print("вывод дочернего"); print("предупреждение", file=sys.stderr); sys.exit('+code+')'],
        check=True)
    return {"counts": {"fine": {"river_segments": 2}}}

real_capture = manager.run_journal.capture
import time
def capture(path):
    return real_capture(path, heartbeat_seconds=0.02)

def with_pause(*a, **k):
    time.sleep(0.10)
    return build(*a, **k)

with patch.object(m, "guard", return_value=nullcontext()), patch("jobs.run", side_effect=with_pause), patch.object(manager.run_journal, "capture", side_effect=capture):
    m.state.mkdir(parents=True)
    try:
        m.worker("rivers")
    except subprocess.CalledProcessError:
        sys.exit(7)
"""


class RunJournalTest(unittest.TestCase):
    def exercise(self, child_exit, expected):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "backend-config.json"
            config.write_text(json.dumps({"root": temp, "python": sys.executable}))
            done = subprocess.run([sys.executable, "-c", FIXTURE, str(config), str(child_exit)],
                                  cwd=BACKEND, capture_output=True, text=True, timeout=15)
            self.assertEqual(done.returncode, expected, done.stderr)
            state = Path(temp) / "work/backend"
            record = json.loads((state / "rivers-status.json").read_text())
            self.assertEqual(record["status"], "complete" if expected == 0 else "failed")
            self.assertGreaterEqual(record["duration_seconds"], 0)
            folder = Path(record["run"])
            self.assertEqual(json.loads((folder / "job.json").read_text()), record)
            path = Path(record["log"])
            self.assertEqual(path.parent, folder)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            log = path.read_text()
            for s in ("Старт", "Задача ещё запущена", "этап в Python", "вывод дочернего", "предупреждение"):
                self.assertIn(s, log)
            self.assertNotIn("предупреждение", done.stdout)
            self.assertNotIn("предупреждение", done.stderr)
            if expected:
                self.assertIn("CalledProcessError", log)
                self.assertFalse((state / "rivers-last-ok.json").exists())
            else:
                self.assertIn("Готово за", log)
                self.assertEqual(record["result"]["counts"]["fine"]["river_segments"], 2)
            console = subprocess.run([sys.executable, str(BACKEND / "manager.py"), "--config", str(config),
                                      "logs", "rivers", "--run", folder.name],
                                     timeout=15, check=True, capture_output=True, text=True)
            self.assertIn("предупреждение", console.stdout)
            history = subprocess.run([sys.executable, str(BACKEND / "manager.py"), "--config", str(config),
                                      "history", "rivers"], timeout=15, check=True, capture_output=True, text=True)
            self.assertIn(record["status"], history.stdout)

    def test_success(self):
        self.exercise(0, 0)

    def test_child_failure_saved(self):
        self.exercise(7, 7)


if __name__ == "__main__":
    unittest.main()
