"""Tests for the night window, two-month cadence and shared Garmin lease."""
from contextlib import closing
from datetime import datetime, time, timezone
import fcntl
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import manager


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root / "backend-config.json"
        self.config.write_text(json.dumps({"root":str(self.root), "python":sys.executable}))
        self.backend = manager.Manager(self.config)
        self.garmin = self.root / "garmin/state"
        self.garmin.mkdir(parents=True)
        self.lease = self.garmin / "pipeline.lock"
        self.lease.touch()
        self.db = self.garmin / "history.sqlite3"
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("CREATE TABLE builds(status TEXT)")

    def test_calendar(self):
        tz = ZoneInfo("Asia/Yekaterinburg")
        def minute(hour, minute):
            return datetime(2026,1,1,hour,minute,tzinfo=tz)
        self.assertFalse(self.backend.can_schedule(minute(20,59))[0])
        self.assertTrue(self.backend.can_schedule(minute(21,0))[0])
        self.assertFalse(self.backend.can_schedule(minute(0,0))[0])
        self.assertTrue(manager.within_window(minute(3,0),time(21),time(6)))
        start = datetime(2025,12,31,21,tzinfo=tz)
        due = datetime(2026,2,28,21,tzinfo=tz)
        self.assertEqual(manager.due_after(start),due)
        manager.save(self.backend.state/"rivers-last-ok.json",{"finished":start.isoformat()})
        self.assertFalse(self.backend.can_schedule(due.replace(day=27))[0])
        self.assertTrue(self.backend.can_schedule(due.astimezone(timezone.utc))[0])
        manager.save(self.backend.state/"rivers-status.json", {"status":"failed","finished":due.isoformat()})
        self.assertFalse(self.backend.can_schedule(due.replace(hour=22))[0])

    def test_mutual_exclusion(self):
        with patch.object(manager, "active", return_value=False), patch.object(self.backend,"garmin_state",return_value=self.garmin):
            with self.lease.open("r+") as actor:
                fcntl.flock(actor,fcntl.LOCK_SH | fcntl.LOCK_NB)
                with self.assertRaisesRegex(manager.Deferred,"Garmin занята"):
                    with self.backend.guard():
                        self.fail("An active Garmin job was not guarded")
                fcntl.flock(actor,fcntl.LOCK_UN)
                with self.backend.guard():
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(actor,fcntl.LOCK_SH | fcntl.LOCK_NB)
                    with self.assertRaisesRegex(manager.Deferred,"River Range"):
                        with self.backend.guard():
                            self.fail("Second River Range job acquired the lease")
            with closing(sqlite3.connect(self.db)) as connection, connection:
                connection.execute("INSERT INTO builds VALUES('running')")
            with self.assertRaisesRegex(manager.Deferred,"незавершённая"):
                with self.backend.guard():
                    self.fail("Garmin lock upgrade gap not guarded")
            self.lease.unlink()
            with self.assertRaisesRegex(RuntimeError,"pipeline.lock"):
                with self.backend.guard():
                    self.fail("Missing Garmin lease should fail closed")
            self.assertFalse(self.lease.exists())

    def test_no_start_outside_window(self):
        stamp = datetime(2026,1,1,10,tzinfo=timezone.utc)
        with patch.object(manager,"now",return_value=stamp), patch.object(self.backend,"guard") as guard:
            self.backend.worker("rivers",scheduled=True)
            guard.assert_not_called()

    def test_legacy_blocks(self):
        with patch.object(manager, "active", side_effect=lambda name,user: name=="river-range-russia-streams.service"):
            with self.assertRaisesRegex(manager.Deferred,"russia-streams"):
                with self.backend.guard():
                    self.fail("Legacy job was allowed to overlap")

    def test_garmin_config_from_actual_work_root(self):
        host = self.root/"garmin"/"host.yaml"
        host.write_text("schema_version: 1\npaths:\n  work_root: " + str(self.garmin.parent) + "\n")
        self.backend.cfg["garmin_host"] = str(host)
        reply = subprocess.CompletedProcess([],0,str(host.parent)+"\n","")
        with patch.object(manager,"ctl",return_value=reply):
            self.assertEqual(self.backend.garmin_state(),self.garmin)
        reply.stdout = str(self.root/"another-project")+"\n"
        with patch.object(manager,"ctl",return_value=reply):
            with self.assertRaisesRegex(RuntimeError,"Garmin запускается из"):
                self.backend.garmin_state()


if __name__ == "__main__":
    unittest.main()
