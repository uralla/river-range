from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from backend import task_status as tasks


class Status(unittest.TestCase):
    def test_source_retry(self):
        import fcntl
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"metadata").mkdir()
            (root/"locks").mkdir()
            key = "europe+finland+finland"
            path = root/"metadata"/(key+".status")
            path.write_text(json.dumps(dict(action="retry",attempt=1,attempts=4,reason="md5",
                                            error="PRIVATE",url="PRIVATE",retry_at=123)))
            data = dict(sources=[])
            with (root/"locks"/key).open("w") as lock:
                fcntl.flock(lock,fcntl.LOCK_EX)
                tasks.sources(root,root,data)
            item = data["sources"][0]
            self.assertEqual((item["state"], item["attempt"],item["retry_at"]),("retry",1,123))
            self.assertIn("MD5",item["reason"])
            self.assertNotIn("PRIVATE",json.dumps(data))
            tasks.sources(root,root,data)
            self.assertEqual(data["sources"][-1]["state"],"interrupted")
            self.assertNotIn("retry_at",data["sources"][-1])

    def test_public_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = root/"index"
            store.mkdir()
            (store/"monitor.json").write_text(json.dumps(dict(timestamp=time.time(),active=2,
                edge=dict(received=time.time(),hits=12,secret="PRIVATE"),requests=["PRIVATE"])))
            path = root/"national/261207"
            path.mkdir(parents=True)
            (path/"progress.json").write_text(json.dumps(dict(pid=8, phase="map",completed=1787,
                total=1787,error="PRIVATE",map_stage="combining",map_done=39,map_total=1607)))
            server = root/"backend/server"
            server.mkdir(parents=True)
            with closing(sqlite3.connect(server/"tasks.sqlite3")) as db:
                db.executescript("""CREATE TABLE queue(id,job,state,due,detail);
                    INSERT INTO queue VALUES(4,'relief','waiting',1,'Garmin PRIVATE');""")
            garmin=root/"garmin.db"
            with closing(sqlite3.connect(garmin)) as db:
                db.executescript("""CREATE TABLE builds(build_id,product,status,created_at,finished_at);
                    CREATE TABLE stage_attempts(build_id,stage_name,attempt_id,command_json);
                    INSERT INTO builds VALUES(1,'ural','running','2026-12-01T10:00:00+05:00',NULL);
                    INSERT INTO stage_attempts VALUES(1,'splitter',1,'PRIVATE');""")
            fields = dict(ActiveState="active",MainPID="8")
            units = {tasks.unit("basins"):fields,tasks.unit("map"):fields,tasks.unit("tunnel"):fields}
            with patch.object(tasks.monitor,"unit_snapshot",side_effect=[(units,""),({tasks.GARMIN:fields},"")]), \
                 patch.object(tasks.monitor,"unit_journal",return_value=(["PRIVATE","[1/2] Водосбор 123 PRIVATE"],"")):
                data = tasks.sample(root,store,root,garmin)
            self.assertEqual(data["active_count"],2)
            self.assertEqual(data["active"][0]["done"],39)
            self.assertEqual(data["active"][1]["phase"],"splitter")
            self.assertEqual(data["queue"][0]["state"],"waiting")
            self.assertEqual(data["tiles"]["edge"]["hits"],12)
            self.assertNotIn("PRIVATE",json.dumps(data))
            self.assertEqual(tasks.progress(root,"basins",{"MainPID":"99"}),{})

    def test_manager_history(self):
        lines = "\n".join(json.dumps(dict(MESSAGE=msg,__REALTIME_TIMESTAMP=t*1000000))
            for t,msg in [(10,"Started river-range-basins.service - PRIVATE"),
                          (35,"river-range-basins.service: Failed with result 'exit-code'.")])
        with patch.object(tasks.monitor,"command",return_value=(lines,"")):
            item, = tasks.recent_units()
        self.assertEqual(item["seconds"],25)
        self.assertEqual(item["state"],"failed")

    def test_newest_first_history(self):
        rows = [(0,"Started ",1),(1,"Failed with result ",1),(13,"Started ",1),
                (2456,"Failed with result ",1),(2460,"Started ",1),
                (2465,"Started ",2),(2481,"Stopped ",2),(2500,"Failed with result ",2)]
        lines = "\n".join(json.dumps(dict(USER_UNIT="river-range-basins.service",
            MESSAGE=msg,__REALTIME_TIMESTAMP=(t+1000)*1000000,_BOOT_ID=str(boot)))
            for t,msg,boot in reversed(rows))
        with patch.object(tasks.monitor,"command",return_value=(lines,"")):
            self.assertEqual([x["seconds"] for x in tasks.recent_units()],[1,2443,16,None])

    def test_missing_data(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(tasks.monitor,"unit_snapshot",return_value=({},"")):
            root=Path(tmp)
            data=tasks.sample(root,root,root,root/"missing")
            self.assertIn("Garmin",data["unavailable"])
            self.assertIn("Тайлы",data["unavailable"])
            self.assertFalse((root/"missing").exists())

    def test_disk_levels(self):
        from types import SimpleNamespace
        monitor = tasks.monitor
        def usage(used):
            return SimpleNamespace(total=105, used=used, free=100-used)
        with patch.object(monitor.os.path, "ismount", return_value=True) as mounted, \
                patch.object(monitor.shutil, "disk_usage", side_effect=[usage(90),usage(95),usage(96)]*2):
            data = tasks.resources(Path("/mnt/nod/river-range/work"))
            mounted.assert_called_once_with("/mnt/GDI")
            self.assertEqual(data["gdi_free"],4)
            self.assertEqual(data["disks"]["GDI"]["total"],105)
            self.assertEqual([d["state"] for d in data["disks"].values()],["ok","warning","critical"])
            rows = list(monitor.disk_rows(Path("/mnt/nod")))
            self.assertIn("1;33m",monitor.frame_row(rows[1],True))
            self.assertIn("1;31m",monitor.frame_row(rows[2],True))

    def test_missing_gdi(self):
        monitor = tasks.monitor
        with patch.object(monitor.os.path, "ismount", return_value=False), \
                patch.object(monitor.shutil,"disk_usage",wraps=monitor.shutil.disk_usage) as usage:
            data = tasks.resources(Path("/"))
            self.assertEqual(usage.call_count,2)
            self.assertIsNone(data["gdi_free"])
            self.assertEqual(data["disks"]["GDI"],dict(state="unmounted"))
        with patch.object(monitor.os.path,"ismount", return_value=True), \
                patch.object(monitor.shutil,"disk_usage",side_effect=PermissionError):
            data = tasks.resources(Path("/"))
            self.assertEqual(data["disks"]["GDI"],dict(state="unavailable"))
            self.assertGreater(data["ram_total"],0)
