from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from tools.export_all import prepare


class Export(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.active = self.work/"release"
        self.http = self.active/"http"
        release = "ru-20261213-152244"
        self.files = self.http/"downloads"/release
        self.files.mkdir(parents=True)
        self.meta = dict(release=release, basins=[])
        for key in ("1","2"):
            with closing(sqlite3.connect(self.files/(key+".gpkg"))) as db, db:
                db.executescript("""
                    CREATE TABLE gpkg_contents(table_name,min_x,max_x,min_y,max_y);
                    CREATE TABLE gpkg_geometry_columns(table_name);
                    INSERT INTO gpkg_geometry_columns VALUES ('osm_segments');
                    CREATE TABLE osm_segments(fid INTEGER PRIMARY KEY,geom BLOB,basin_id TEXT,
                                              node_from INTEGER,node_to INTEGER,river_index INTEGER);
                """)
                db.execute("INSERT INTO osm_segments VALUES(1,x'abc0',?,1,2,7)",(key,))
            self.meta["basins"].append(dict(id=key,rows=1))
        self.write()

    def write(self):
        (self.http/"current.json").write_text(json.dumps(self.meta))

    def test_merge_and_reuse(self):
        dest = prepare(self.work,self.active)
        self.assertEqual(dest,self.files/"all.gpkg")
        with closing(sqlite3.connect(dest)) as db:
            self.assertEqual(list(db.execute("SELECT basin_id,node_from,node_to,river_index,hex(geom) "
                                             "FROM osm_segments ORDER BY fid")),
                             [("1",1,2,7,"ABC0"),("2",3,4,7,"ABC0")])
        inode = dest.stat().st_ino
        self.assertEqual(prepare(self.work,self.active).stat().st_ino,inode)

    def test_bad_rows(self):
        self.meta["basins"][1]["rows"] = 2
        self.write()
        with self.assertRaises(ValueError):
            prepare(self.work,self.active)
        self.assertFalse((self.files/"all.gpkg").exists())

    def test_missing(self):
        (self.files/"1.gpkg").unlink()
        with self.assertRaises(ValueError):
            prepare(self.work,self.active)
        self.assertFalse((self.files/"all.gpkg").exists())
